"""analyst-days CLI.

Modes (Phase 1):
  --discover                   scan_8k + scan_tavily + classify for each ticker,
                               upsert events into events.db
  --discover --dry-run         same, but no DB writes — prints proposed events
  --status                     print DB stats + upcoming events
  --weekly                     discover → remind → Monday digest one-shot
                               (the Monday cron entry point)
  --remind                     T-30 / T-7 / day-of reminder fan-out
  --monday-digest              Monday "forward 30/7" digest → Slack + email
  --friday-digest              Friday "on the radar" digest → Slack

Phases 2+ swap the universe iterator (HC Services / MedTech / full universe);
the rest of the pipeline is universe-agnostic.
"""
from __future__ import annotations

import argparse
import html
import json
import os
import sqlite3
import sys
import traceback
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from dotenv import load_dotenv

from src.discovery.classify import (
    ExtractionResult,
    classify_ticker,
    get_client,
)
from src.discovery import scan_edgar_fts
from src.discovery import company_sources
from src.discovery import ir_feeds
from src.discovery.scan_edgar import EdgarScanError
from src.discovery.web_source import WebSource
from src.discovery.date_grounding import event_date_grounded, grounded_in_any
from src.outputs import gcal as gcal_out
from src.outputs import gmail as gmail_out
from src.outputs import slack as slack_out
from src.outputs import ticktick as ticktick_out
from src import digest as digest_mod
from src.state.events_repo import (
    AUTHORITATIVE_SOURCE_TYPES,
    CandidateEvent,
    CandidateSource,
    PUSHABLE_EVENT_TYPES,
    find_event,
    find_sibling_event,
    recompute_statuses,
    retire_event,
    upcoming_events,
    upsert_event,
    tentative_events,
    held_marquee_events,
    held_event_date,
    ranked_sources,
    CLAIM_PREFIX,
)
from src.state.schema import init_db, schema_version, CURRENT_SCHEMA_VERSION
from src.universe import Ticker, load_scan_universe
from src import reminders as reminders_mod
from src import health as health_mod
from src import state_guard


CONFIRMED_STATUSES = ("confirmed", "reminded_30", "reminded_7", "day_of")

# The three --weekly phases, in run order. Named once so the isolation driver
# and the "phases not reached" diagnostic cannot drift apart.
WEEKLY_PHASES = ("discover", "remind", "digest", "conferences")

# HEALTH_REPORTING.md 4.1: the error block is "a code block, last ~20 lines".
ERROR_TAIL_LINES = 20

# Breadcrumb for an abort that never reached a heartbeat. Read by the
# `Health heartbeat fallback` step in both workflows (`tail -n 20`), which
# otherwise has only a constant sentence to post. `.health/` is gitignored.
CRASH_PATH = Path(".health") / "crash.txt"


def _ascii(text: object) -> str:
    """Render arbitrary data ASCII-safe for a console / log / Slack payload.

    Sanitizing the format string is not enough -- the DATA is what carries the
    non-ASCII here. The 2026-07-27 abort's own traceback ends in
    `KeyError: '\\ufeffTicker'`, and printing that to a cp1252 console raises
    UnicodeEncodeError, killing the process before it can report anything.
    `backslashreplace` also keeps the escape visible, which is the diagnosis.
    """
    return str(text).encode("ascii", "backslashreplace").decode("ascii")


def _write_crash_breadcrumb() -> None:
    """Persist the active traceback so the workflow's `if: always()` fallback
    can post real diagnostics instead of a fixed sentence.

    Best-effort by design: a failure writing the breadcrumb must never mask the
    original exception that we are on our way to re-raising.
    """
    try:
        CRASH_PATH.parent.mkdir(parents=True, exist_ok=True)
        CRASH_PATH.write_text(_ascii(traceback.format_exc()), encoding="utf-8")
        print(f"[crash] wrote {CRASH_PATH}", file=sys.stderr)
    except Exception as e:  # noqa: BLE001 -- must not mask the real failure
        print(f"[crash] could not write {CRASH_PATH}: {e!r}", file=sys.stderr)


def _clear_crash_breadcrumb() -> None:
    """Drop a breadcrumb left by a previous local run -- a stale crash.txt is a
    false diagnosis. (CI checks out fresh, so this is local hygiene.)"""
    try:
        CRASH_PATH.unlink(missing_ok=True)
    except OSError:
        pass


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


DEFAULT_DB = "data/events.db"
DEFAULT_LOOKBACK_DAYS = 14


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# --------------------------------------------------------------------------
# Conversion: ExtractedEvent (LLM output) → CandidateEvent (DB write shape)
# --------------------------------------------------------------------------


def _event_grounded(extracted, source_text_by_url: dict[str, str]) -> bool:
    """Date-grounding gate for one classifier output row.

    Grounds the precise start date against the RAW text of the source the
    classifier CITED (not the rationale, and not every hit for the ticker —
    grounding against unrelated hits could ground a wrong date that happens to
    appear elsewhere). If the cited URL isn't among our fetched hits (rare —
    the model echoes bundle URLs), fall back to the union of this ticker's
    source texts rather than holding every such event tentative.
    """
    if extracted.date_imprecise or not extracted.start_date:
        return False
    cited = source_text_by_url.get(extracted.source_url or "")
    if cited is not None:
        return event_date_grounded(extracted.start_date, cited)
    return grounded_in_any(extracted.start_date, list(source_text_by_url.values()))


def _to_candidate(
    ticker: Ticker,
    extracted,
    edgar_hit_urls: set[str],
    grounded: bool,
    source_text_by_url: Optional[dict] = None,
    company_links=(),
    identity_text_by_url: Optional[dict] = None,
) -> CandidateEvent:
    """Build a CandidateEvent (with sources) from one classifier output row.

    `grounded` is the date-grounding-gate decision (see _event_grounded).
    """
    raw = (source_text_by_url or {}).get(extracted.source_url or "", "")
    src = CandidateSource(
        source_type=company_sources.source_type(
            extracted.source_url or "", ticker,
            text=(identity_text_by_url or {}).get(extracted.source_url or "", raw),
            edgar_urls=edgar_hit_urls, company_links=company_links),
        source_url=extracted.source_url,
        source_excerpt=(raw + "\nClassifier rationale: " + extracted.rationale).strip(),
    )
    if source_text_by_url is not None and extracted.source_url not in source_text_by_url \
            and extracted.source_url not in edgar_hit_urls:
        src.source_type = "TAVILY_HIT"  # an invented URL cannot acquire issuer authority
    # If classifier picked an EDGAR URL but mis-tagged source_type, normalize.
    if extracted.source_url and extracted.source_url in edgar_hit_urls:
        src.source_type = "8K"

    return CandidateEvent(
        ticker=ticker.ticker,
        company_name=ticker.company_name,
        event_type=extracted.event_type,
        start_date=extracted.start_date,
        end_date=extracted.end_date,
        multi_day=bool(extracted.multi_day),
        date_imprecise=bool(extracted.date_imprecise),
        imprecise_hint=extracted.imprecise_hint,
        confidence=float(extracted.confidence),
        date_grounded=bool(grounded),
        sources=[src],
    )


def _raw_web_text(hit: dict) -> str:
    # New model-answer hits explicitly carry source-only text. Legacy cached
    # titles sometimes came from model labels, so only their snippets are raw.
    if "source_text" in hit:
        return hit["source_text"]
    if "verified" in hit:
        return hit.get("snippet") or ""
    return f"{hit.get('title', '')} {hit.get('snippet', '')}"


def _claim_candidate(company, hit):
    from src.discovery.web_answers import _safe_url
    day, etype = hit.get("claimed_date"), hit.get("claimed_type")
    if etype not in PUSHABLE_EVENT_TYPES or not day or not _safe_url(hit.get("url") or ""):
        return None
    try:
        if date.fromisoformat(day).isoformat() != day:
            return None
    except (ValueError, TypeError):
        return None
    if event_date_grounded(day, _raw_web_text(hit)):
        return None
    return CandidateEvent(
        ticker=company.ticker, company_name=company.company_name, event_type=etype,
        start_date=None, date_imprecise=True, imprecise_hint=CLAIM_PREFIX + day,
        confidence=0.0, date_grounded=False,
        sources=[CandidateSource(source_type="TAVILY_HIT", source_url=hit["url"],
                                 source_excerpt=_raw_web_text(hit))])


# A marquee day named outright on the company's own events calendar, with the date in
# the calendar's own text. No model is involved, so there is no model confidence to
# report: this is the code's fixed value for "the company published it" (the backfill's
# web pass does the same with 0.90). It still clears the 0.85 bar only together with
# the date-grounding gate and an authoritative source, both checked as usual.
FEED_CONFIDENCE = 0.95


def _feed_candidate(company, event) -> CandidateEvent:
    multi = event["end"] != event["start"]
    return CandidateEvent(
        ticker=company.ticker, company_name=company.company_name,
        event_type=event["event_type"], start_date=event["start"],
        end_date=event["end"] if multi else None, multi_day=multi,
        date_imprecise=False, imprecise_hint=None, confidence=FEED_CONFIDENCE,
        # The gate reads the calendar's own text. That text includes the date field
        # this date was parsed from, so the check that can actually fail is the
        # feed's proven month/day order (company_sources.q4_events).
        date_grounded=bool(event.get("order_proven"))
        and event_date_grounded(event["start"], event["text"]),
        sources=[CandidateSource(
            source_type="IR_PAGE", source_url=event["url"],
            source_excerpt=(event["text"][:1400] + "\nClassifier rationale: Listed on the "
                            f"company's own events calendar as \"{event['title']}\"."))])


def _held_lines(conn, today_iso=None) -> list[tuple[str, str]]:
    out = []
    for row in held_marquee_events(conn, today_iso, horizon_days=14):
        sources = ranked_sources(conn, row["id"])
        url = next((s["source_url"] for s in sources if s["source_url"]), "")
        label = ticktick_out.EVENT_TYPE_LABELS[row["event_type"]]
        out.append((f"{row['ticker']} - {label} - {held_event_date(row)}: unconfirmed, check by hand", url))
    return out


# --------------------------------------------------------------------------
# Modes
# --------------------------------------------------------------------------


def cmd_discover(args: argparse.Namespace) -> int:
    universe = load_scan_universe()
    if args.tickers:
        wanted = {t.upper() for t in args.tickers}
        universe = [t for t in universe if t.ticker.upper() in wanted]
    if args.limit and args.limit > 0:
        universe = universe[: args.limit]

    print(f"[discover] universe={len(universe)} dry_run={args.dry_run} "
          f"lookback_days={args.lookback}")
    print()

    client = get_client()

    # DB connection only opens when we'll actually write.
    conn = None
    if not args.dry_run:
        # Board #456: under CI a missing state DB is a loss event, not a first run.
        # cmd_weekly runs this guard before any phase; this is the direct
        # `--discover` path, and the backstop if the workflow step is removed.
        if state_guard.require_state(Path(args.db)):
            args.health_db_bootstrap = True
        conn = init_db(args.db)
        assert schema_version(conn) == CURRENT_SCHEMA_VERSION
        if getattr(args, "health_db_bootstrap", False):
            state_guard.record_bootstrap(conn)

    summary = {
        "tickers_scanned": 0,
        "edgar_hits_total": 0,
        "tavily_hits_total": 0,
        "events_extracted": 0,
        "events_inserted": 0,
        "events_merged": 0,
        "errors": 0,
        "edgar_no_cik": 0,
        "web_codex": 0,
        "web_perplexity": 0,
        "web_tavily": 0,
        "web_unverified": 0,
        "web_fallback_warning": "",
        "source_failures": [],
        "unverified_claims": [],
        "pages_unreadable": [],
        "feed_mapped": 0,
        "feed_read": 0,
        "feed_events": [],
    }
    # Attach early: even a later exception must leave its named failures visible.
    args.health_discover = summary
    read_conn = conn
    if args.dry_run and Path(args.db).exists():
        read_conn = sqlite3.connect(Path(args.db).resolve().as_uri() + "?mode=ro", uri=True)
        read_conn.row_factory = sqlite3.Row
    held = held_marquee_events(read_conn) if read_conn is not None else []
    held_by_ticker = {}
    for row in held:
        held_by_ticker.setdefault(row["ticker"], []).append(row)
    scan_tickers = {t.ticker for t in universe}
    missing = set(held_by_ticker) - scan_tickers
    extra_held = []
    if missing:
        try:
            extra_held = company_sources.load_held_companies(missing)
            missing -= {t.ticker for t in extra_held}
            if missing:
                raise ValueError("no issuer metadata for " + ", ".join(sorted(missing)))
        except Exception as exc:
            summary["errors"] += 1
            summary["source_failures"].append(f"held-event universe lookup: {exc}")
    worklist = universe + extra_held

    # Web hits: the Mac's Codex cache where it is fresh and covers the name, else a live
    # search (see web_source). Which one served each name is counted, never assumed.
    web = WebSource.load()
    if web.cache_problem:
        print(f"[discover] web search: {web.cache_problem} -> searching live")
    else:
        print(f"[discover] web search: Codex cache covers {len(web.cache)} name(s)")

    # One EDGAR full-text pass for the whole scan set, matched on CIK (see
    # scan_edgar_fts). A name with no CIK is not an error: it files nothing with the
    # SEC that we can key on, and the web search below still covers it.
    cik_to_tickers, no_cik = scan_edgar_fts.cik_map(universe)
    summary["edgar_no_cik"] = len(no_cik)
    edgar_by_ticker: dict[str, list] = {}
    try:
        fts = scan_edgar_fts.scan_universe(cik_to_tickers, lookback_days=args.lookback)
        edgar_by_ticker = fts.hits_by_ticker
        print(f"[discover] EDGAR full-text: {fts.documents_searched} document(s) in window, "
              f"{fts.filings_matched} filing(s) by scan-set filers, {fts.hit_count} hit(s); "
              f"{len(no_cik)} name(s) have no CIK (web search only)")
        for msg in fts.errors:
            print(f"  EDGAR document error: {msg}")
        summary["errors"] += len(fts.errors)
        summary["source_failures"].extend(f"EDGAR: {msg}" for msg in fts.errors)
    except EdgarScanError as e:
        # The whole EDGAR leg is down. Count it once and carry on with web search:
        # the heartbeat goes `partial`, and next week's 14-day window overlaps this one.
        print(f"[discover] EDGAR error: {e}")
        summary["errors"] += 1
        summary["source_failures"].append(f"EDGAR: {e}")
    # One additional CIK-matched pass for held rows, not a wider scan-set sweep.
    retry_universe = [t for t in worklist if t.ticker in held_by_ticker]
    if retry_universe:
        oldest = min(date.fromisoformat(r["first_seen_at"][:10]) for r in held)
        # Capped at a year: the full-text pass is one query over all of EDGAR and
        # refuses past its 10,000-result ceiling, so an old hold must not widen it
        # without bound.
        lookback = min(365, max(180, (date.today() - oldest).days + 90, args.lookback))
        retry_ciks, _ = scan_edgar_fts.cik_map(retry_universe)
        try:
            retry = scan_edgar_fts.scan_universe(retry_ciks, lookback_days=lookback)
            for symbol, hits in retry.hits_by_ticker.items():
                existing = {h.url: h for h in edgar_by_ticker.get(symbol, [])}
                existing.update({h.url: h for h in hits})
                edgar_by_ticker[symbol] = list(existing.values())
            summary["errors"] += len(retry.errors)
            summary["source_failures"].extend(f"held-event EDGAR: {e}" for e in retry.errors)
        except EdgarScanError as exc:
            summary["errors"] += 1
            summary["source_failures"].append(f"held-event EDGAR: {exc}")
    # The companies' own events calendars (see ir_feeds): one request per mapped name,
    # read as data. This is what confirms a day the company has put on its calendar
    # weeks ahead, whether or not a search or a filing ever mentions it.
    feed_scan = ir_feeds.FeedScan()
    try:
        feed_scan = ir_feeds.scan_feeds(universe, date.today())
        print(f"[discover] company events calendars: {feed_scan.read} of {feed_scan.mapped} "
              f"mapped name(s) read; {sum(map(len, feed_scan.strict.values()))} upcoming "
              f"marquee day(s), {sum(map(len, feed_scan.loose_hits.values()))} for the classifier")
    except Exception as exc:
        feed_scan.errors.append(f"company events calendars: {exc}")
    summary["feed_mapped"], summary["feed_read"] = feed_scan.mapped, feed_scan.read
    summary["errors"] += len(feed_scan.errors)
    summary["source_failures"].extend(feed_scan.errors)
    print()

    for t in worklist:
        print(f"=== {t.ticker} ({t.company_name}) ===")
        edgar_hits = edgar_by_ticker.get(t.ticker, [])

        try:
            tavily_hits = web.hits_for(
                t.ticker, t.company_name, max_results=args.tavily_results
            ) if t.ticker in scan_tickers else []
        except Exception as e:
            print(f"  Web search error: {type(e).__name__}: {e}")
            tavily_hits = []
            summary["errors"] += 1
            summary["source_failures"].append(f"{t.ticker} web search: {e}")

        # Preserve the original claim even when refreshing its page fails. Fetch
        # failures are data, not evidence that no event exists.
        for hit in tavily_hits:
            if hit.get("fetch_error"):
                summary["pages_unreadable"].append(t.ticker)
                print(f"  cited page unreadable: {hit.get('url')}: {hit['fetch_error']}")
        claims = [h for h in tavily_hits if _claim_candidate(t, h)]
        pending = held_by_ticker.get(t.ticker, [])
        if claims or pending:
            urls = [h.get("url") for h in tavily_hits]
            for row in pending:
                urls.extend(s["source_url"] for s in ranked_sources(read_conn, row["id"]))
            day = claims[0]["claimed_date"] if claims else held_event_date(pending[0])
            fresh, failures = company_sources.read_company_sources(t, urls, day)
            summary["errors"] += len(failures)
            summary["source_failures"].extend(failures)
            by_url = {h["url"]: h for h in tavily_hits}
            for hit in fresh:
                previous = by_url.get(hit["url"], {})
                by_url[hit["url"]] = {**previous, **hit}
            tavily_hits = list(by_url.values())
        for hit in tavily_hits:
            claim = _claim_candidate(t, hit)
            if claim is not None:
                summary["unverified_claims"].append(t.ticker)
                if conn is not None:
                    # A precise row supersedes this hint; do not resurrect it.
                    # Same day under another type, or a day either side, is the same
                    # event: a hint beside it would read "unconfirmed" for ever.
                    existing = (find_event(conn, t.ticker, claim.event_type, hit["claimed_date"])
                                or find_sibling_event(conn, t.ticker, hit["claimed_date"]))
                    if existing is None:
                        _, _, is_new = upsert_event(conn, claim)
                        summary["events_inserted" if is_new else "events_merged"] += 1

        for event in feed_scan.strict.get(t.ticker, []):
            cand = _feed_candidate(t, event)
            print(f"  -> {cand.event_type:20} start={cand.start_date}  company calendar: "
                  f"\"{event['title']}\"  grounded={cand.date_grounded}")
            summary["feed_events"].append(f"{t.ticker} {cand.event_type} {cand.start_date}")
            if conn is not None:
                event_id, status, is_new = upsert_event(conn, cand)
                summary["events_inserted" if is_new else "events_merged"] += 1
                if not is_new:
                    conflict = _date_conflict(conn, event_id, cand)
                    if conflict:
                        summary.setdefault("date_conflicts", []).append(conflict)
                        print(f"     ! {conflict} -> merged as one event; check the date")
                print(f"     -> DB event_id={event_id} status={status} "
                      f"{'(new)' if is_new else '(merged)'}")
        tavily_hits = list(tavily_hits) + feed_scan.loose_hits.get(t.ticker, [])

        summary["tickers_scanned"] += int(t.ticker in scan_tickers)
        summary["edgar_hits_total"] += len(edgar_hits)
        summary["tavily_hits_total"] += len(tavily_hits)

        print(f"  EDGAR: {len(edgar_hits)} hit(s)  Web: {len(tavily_hits)} hit(s)")

        if not edgar_hits and not tavily_hits:
            print()
            continue

        edgar_dicts = [h.to_dict() for h in edgar_hits]
        tavily_dicts = list(tavily_hits)      # already dicts, whichever source served them
        try:
            result: ExtractionResult = classify_ticker(
                client,
                t.ticker,
                t.company_name,
                edgar_dicts,
                tavily_dicts,
            )
        except Exception as e:
            print(f"  Classifier error: {type(e).__name__}: {e}")
            summary["errors"] += 1
            summary["source_failures"].append(f"{t.ticker} classifier: {e}")
            print()
            continue

        edgar_urls = {h.url for h in edgar_hits}
        # Raw source text the classifier read, keyed by URL — used by the
        # date-grounding gate (NOT the model's rationale, which would be
        # circular). Keyed by URL so we ground against the CITED source, not
        # every hit for the ticker.
        source_text_by_url: dict[str, str] = {}
        for d in edgar_dicts:
            if d.get("url"):
                source_text_by_url[d["url"]] = d.get("excerpt", "")
        for d in tavily_dicts:
            if d.get("url"):
                source_text_by_url[d["url"]] = _raw_web_text(d)
        company_links = {u for h in tavily_dicts for u in h.get("company_links", [])}
        identity_text_by_url = {h["url"]: h.get("identity_text", _raw_web_text(h))
                                for h in tavily_dicts if h.get("url")}
        summary["events_extracted"] += len(result.events)

        for e in result.events:
            grounded = _event_grounded(e, source_text_by_url)
            print(
                f"  -> {e.event_type:20} start={e.start_date or '?':10}  "
                f"multi={e.multi_day}  imprecise={e.date_imprecise}  "
                f"conf={e.confidence:.2f}  grounded={grounded}"
            )
            print(f"     {e.rationale[:160]}")
            precise = not e.date_imprecise and bool(e.start_date)
            if precise and not grounded:
                print("     ! date NOT found in cited source text -> held tentative "
                      "(wrong-date guard)")
            # Weak-source guard: marquee event whose cited source is a generic
            # web hit (not 8-K / IR / press release) can't single-source-confirm.
            cand = _to_candidate(t, e, edgar_urls, grounded, source_text_by_url, company_links,
                                 identity_text_by_url)
            eff_auth = cand.sources[0].source_type in AUTHORITATIVE_SOURCE_TYPES
            if precise and grounded and e.event_type in PUSHABLE_EVENT_TYPES \
                    and not eff_auth:
                print("     ! only a generic web source -> held tentative "
                      "(needs 8-K/IR corroboration)")
            if args.dry_run:
                continue

            event_id, status, is_new = upsert_event(conn, cand)
            if is_new:
                summary["events_inserted"] += 1
            else:
                summary["events_merged"] += 1
                conflict = _date_conflict(conn, event_id, cand)
                if conflict:
                    summary.setdefault("date_conflicts", []).append(conflict)
                    print(f"     ! {conflict} -> merged as one event; check the date")
            print(f"     -> DB event_id={event_id} status={status} "
                  f"{'(new)' if is_new else '(merged)'}")
        print()

    # Past marquee days from the calendars, kept for "when did they last hold one".
    if not args.dry_run and feed_scan.history:
        try:
            ir_feeds.merge_history(feed_scan.history)
        except Exception as exc:
            summary["errors"] += 1
            summary["source_failures"].append(f"company event history file: {exc}")

    # End-of-run fan-out: idempotent, retries failures next run.
    if conn is not None and not args.dry_run:
        fan_summary = _fan_out_confirmed(conn, args)
        summary.update(fan_summary)
        summary["held_urgent"] = [label for label, _ in _held_lines(conn)]
        summary["unverified_claims"] = sorted({r["ticker"] for r in held_marquee_events(conn)
                                               if not r["start_date"]})
        conn.close()
    if read_conn is not None and read_conn is not conn:
        read_conn.close()

    summary.update(web_codex=web.counts["codex"], web_perplexity=web.counts["perplexity"],
                   web_tavily=web.counts["tavily"], web_unverified=web.unverified,
                   web_fallback_warning=web.fallback_warning())
    print("---")
    print(f"summary: {json.dumps(summary, indent=2)}")
    # Stash for the weekly health heartbeat (see cmd_weekly / _post_weekly_health).
    args.health_discover = summary
    return 0


def _fanout_candidates(conn, today_iso: str) -> list:
    """Confirmed, pushable, precise-dated events eligible to fan out.

    The past-date backstop lives here too (not just in confirmation): a
    grounded row whose date has since passed — or a legacy confirmed row
    predating the backstop — must not be (re-)posted to Slack/Calendar/TickTick.
    So we floor on `start_date >= today`.
    """
    status_placeholders = ",".join(["?"] * len(CONFIRMED_STATUSES))
    type_placeholders = ",".join(["?"] * len(PUSHABLE_EVENT_TYPES))
    pushable_types = sorted(PUSHABLE_EVENT_TYPES)
    # Join the primary (oldest) source so the Slack ping can render an
    # announcement link (event_sources.source_url). e.* keeps every column the
    # fan-out to Calendar/TickTick relies on.
    return conn.execute(
        f"SELECT e.*, "
        f" (SELECT s.source_type FROM event_sources s "
        f"   WHERE s.event_id = e.id ORDER BY s.id ASC LIMIT 1) AS source_type, "
        f" (SELECT s.source_url FROM event_sources s "
        f"   WHERE s.event_id = e.id ORDER BY s.id ASC LIMIT 1) AS source_url "
        f"FROM events e WHERE e.status IN ({status_placeholders}) "
        f"AND e.event_type IN ({type_placeholders}) "
        "AND e.start_date IS NOT NULL AND e.start_date >= ? "
        "ORDER BY e.start_date ASC",
        (*CONFIRMED_STATUSES, *pushable_types, today_iso),
    ).fetchall()


def _date_conflict(conn, event_id: int, cand) -> Optional[str]:
    """A line for the heartbeat when `cand` was merged into a row with another date.

    upsert_event merges a marquee candidate into a stored row one day either
    side (events_repo.find_sibling_event). That is usually one event seen from
    two time zones, but it is also what a moved date looks like, and then the
    calendar holds the old one. So it is reported every run it happens.
    """
    kept = conn.execute(
        "SELECT start_date FROM events WHERE id = ?", (event_id,)
    ).fetchone()
    if not cand.start_date or kept is None or kept["start_date"] == cand.start_date:
        return None
    return (f"{cand.ticker}: a source gives {cand.start_date}, "
            f"stored as {kept['start_date']}")


def _fan_out_confirmed(conn, args: argparse.Namespace) -> dict:
    """Post any confirmed event missing slack/calendar/ticktick output rows.

    Idempotent in two layers. The cheap one is the events.{slack_posted_at,
    calendar_event_id, ticktick_task_id} columns. The one that survives a DB
    REBUILD (board #456: the CI artifact is the only copy of those columns) is
    the natural-key lookup inside gcal.upsert_calendar_event /
    ticktick.upsert_event_task: an existing Calendar event or TickTick task is
    adopted, never duplicated. Slack has no lookup (webhook), so per row the
    order is Calendar -> TickTick -> Slack and an adoption on either is taken as
    proof the event was announced before: slack_posted_at is set, no re-ping.
    A CANCELLED calendar match means the event was retired after fan-out
    (`--retire` or by hand) and the DB that knew it was lost: the row is
    retired as `cancelled` (so reminders, digests and the export skip it in this
    same run), nothing is pushed, and it is named in the heartbeat with the
    one-line SQL to undo it if the deletion was an accident.

    Failures are counted and NAMED in the returned summary (`fanout_errors`,
    `fanout_failures`) so the weekly heartbeat can report `partial` instead of
    `ok`. They deliberately do NOT change cmd_discover's return code: a red
    Monday run's DB is never restored (the restore filters on run conclusion),
    so failing the job over a Calendar outage would roll state back a week
    (Fable review r1, 2026-10-04). A `--no-*` flag is operator intent, never an
    error. A failed channel is retried on the next run.

    Runs recompute_statuses() first so events that newly clear their
    per-type threshold (e.g. after a threshold change) get fanned out
    on this run rather than waiting for the next discover.
    """
    promoted = recompute_statuses(conn)
    if promoted:
        print(f"[fan-out] promoted {promoted} discovered/tentative -> confirmed")

    rows = _fanout_candidates(conn, date.today().isoformat())

    summary = {
        "fanout_slack": 0, "fanout_gcal": 0, "fanout_ticktick": 0,
        "fanout_adopted": 0, "fanout_retired_matches": [],
        "fanout_errors": 0, "fanout_failures": [],
        "ticktick_untagged": [],
    }
    if not rows:
        return summary

    failures: list[str] = summary["fanout_failures"]

    def fail(label: str, exc: BaseException) -> None:
        summary["fanout_errors"] += 1
        failures.append(_ascii(f"{label}: {type(exc).__name__}: {exc}")[:200])

    gcal_service = None            # None = not tried; False = auth failed this run
    gcal_unposted = 0
    ticktick_list_id: Optional[str] = None
    ticktick_disabled = False      # auth/list failure or expired token: stop retrying
    ticktick_unposted = 0
    ticktick_open_tasks: Optional[list] = None   # fetched once per run, on first need
    company_tags = None
    tags_error = ""
    claimed_task_ids = {
        r[0] for r in conn.execute(
            "SELECT ticktick_task_id FROM events WHERE ticktick_task_id IS NOT NULL"
        )
    }
    print(f"[fan-out] {len(rows)} confirmed event(s) to evaluate")

    for row in rows:
        label = f"{row['ticker']} {row['event_type']} {row['start_date']}"
        adopted = False
        retired_match = False

        # Calendar (first: it is the one surface with a durable natural-key index)
        if not row["calendar_event_id"] and not args.no_gcal:
            if gcal_service is None:
                try:
                    gcal_service = gcal_out.get_service()
                except Exception as exc:
                    print(f"  Calendar: auth FAILED ({type(exc).__name__}: {exc}); "
                          "skipping calendar fan-out")
                    gcal_service = False  # sentinel: don't retry auth this run
                    fail("Calendar auth", exc)
            if gcal_service:
                try:
                    res = gcal_out.upsert_calendar_event(gcal_service, conn, row)
                    if res.action == "cancelled_match":
                        retired_match = True
                        summary["fanout_retired_matches"].append(label)
                        # Quarantine the ROW, not just this loop (Codex r2): left
                        # `confirmed`, the remind phase that runs next would ping
                        # T-30/T-7/day-of and the digests/export would publish an
                        # event already identified as retired. `cancelled` is
                        # terminal, so recompute/rediscovery cannot revive it; the
                        # note says how this happened and the heartbeat names it.
                        retire_event(
                            conn, row["id"], new_status="cancelled",
                            reason=("auto (board #456): a CANCELLED Calendar entry carries "
                                    "this event's key; rediscovered after a DB rebuild. If "
                                    "the entry was deleted by accident: UPDATE events SET "
                                    "status='confirmed' WHERE id=" + str(row["id"])),
                        )
                        print(f"  Calendar: {label} -> CANCELLED entry carries this key; "
                              "auto-retired, nothing pushed")
                    else:
                        summary["fanout_gcal"] += 1
                        adopted = adopted or res.action == "adopted"
                        print(f"  Calendar: {label} -> {res.action}")
                except Exception as exc:
                    print(f"  Calendar: {label} -> FAILED ({type(exc).__name__}: {exc})")
                    fail(f"Calendar {label}", exc)
            else:
                gcal_unposted += 1

        # TickTick
        if (not args.no_ticktick
                and not ticktick_disabled and not retired_match):
            if ticktick_list_id is None:
                try:
                    ticktick_list_id = ticktick_out.find_or_create_list()
                    ticktick_open_tasks = ticktick_out.list_open_tasks(ticktick_list_id)
                    try:
                        company_tags = ticktick_out.load_company_tags()
                    except Exception as exc:
                        company_tags = {}
                        tags_error = _ascii(exc)
                except Exception as exc:
                    print(f"  TickTick: auth/list FAILED "
                          f"({type(exc).__name__}: {exc}); skipping fan-out")
                    ticktick_disabled = True
                    fail("TickTick auth/list", exc)
            if ticktick_list_id and not ticktick_disabled:
                try:
                    res = ticktick_out.upsert_event_task(
                        conn, row, ticktick_list_id,
                        open_tasks=ticktick_open_tasks, claimed_ids=claimed_task_ids,
                        tags=(company_tags or {}).get(row["ticker"], ()))
                    if row["ticker"] not in (company_tags or {}):
                        summary["ticktick_untagged"].append(f"{row['ticker']}: {tags_error or 'not in universe.csv'}")
                    if res.task_id:
                        claimed_task_ids.add(res.task_id)
                    summary["fanout_ticktick"] += int(res.action != "unchanged")
                    adopted = adopted or res.action == "adopted"
                    print(f"  TickTick: {label} -> {res.action}")
                except ticktick_out.TickTickTokenExpired as exc:
                    print("  TickTick: token expired - skipping rest")
                    ticktick_disabled = True
                    fail("TickTick token expired", exc)
                except Exception as exc:
                    print(f"  TickTick: {label} -> FAILED ({type(exc).__name__}: {exc})")
                    fail(f"TickTick {label}", exc)
        if ticktick_disabled and not row["ticktick_task_id"] and not args.no_ticktick \
                and not retired_match:
            ticktick_unposted += 1

        # Slack (last: no lookup exists, so it leans on the evidence above)
        if not row["slack_posted_at"] and not args.no_slack:
            if adopted or retired_match:
                conn.execute(
                    "UPDATE events SET slack_posted_at = ? WHERE id = ?",
                    (_utcnow(), row["id"]),
                )
                conn.commit()
                why = "retired" if retired_match else "already on Calendar/TickTick"
                print(f"  Slack: {label} -> not re-posted ({why}; DB was rebuilt)")
                if adopted:
                    summary["fanout_adopted"] += 1
                continue
            try:
                slack_out.post_confirmed(row)
                conn.execute(
                    "UPDATE events SET slack_posted_at = ? WHERE id = ?",
                    (_utcnow(), row["id"]),
                )
                conn.commit()
                summary["fanout_slack"] += 1
                print(f"  Slack: {label} -> posted")
            except Exception as exc:
                print(f"  Slack: {label} -> FAILED ({type(exc).__name__}: {exc})")
                fail(f"Slack {label}", exc)
        elif adopted:
            summary["fanout_adopted"] += 1

    # A disabled channel was counted ONCE above; say how many rows it left unposted.
    if gcal_unposted:
        failures.append(f"Calendar: {gcal_unposted} row(s) not posted (auth failed)")
    if ticktick_unposted:
        failures.append(f"TickTick: {ticktick_unposted} row(s) not posted (channel disabled)")
    if summary["fanout_retired_matches"]:
        print("[fan-out] auto-retired (a cancelled calendar entry carries their key): "
              + ", ".join(summary["fanout_retired_matches"]))
    if summary["fanout_errors"]:
        print(f"[fan-out] {summary['fanout_errors']} failure(s): " + "; ".join(failures))
    return summary


def cmd_status(args: argparse.Namespace) -> int:
    db_path = Path(args.db)
    if not db_path.exists():
        print(f"No DB at {db_path}. Run --discover to populate.")
        return 0
    conn = init_db(args.db)
    today = date.today().isoformat()

    counts = dict(conn.execute(
        "SELECT status, COUNT(*) FROM events GROUP BY status"
    ).fetchall())
    total = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    print(f"DB: {args.db}  schema_version={schema_version(conn)}")
    print(f"  events_total: {total}")
    for s, n in sorted(counts.items()):
        print(f"  {s:20} {n}")
    print()

    upcoming = upcoming_events(conn, today, horizon_days=60)
    print(f"Upcoming (next 60d): {len(upcoming)}")
    for r in upcoming[:20]:
        print(
            f"  {r['start_date']}  {r['ticker']:6}  {r['event_type']:20}  "
            f"conf={r['confidence']:.2f}  status={r['status']}"
        )

    tentative = tentative_events(conn)
    if tentative:
        print()
        print(f"Tentative ({len(tentative)}):")
        for r in tentative[:20]:
            print(
                f"  {r['ticker']:6}  {r['event_type']:20}  "
                f"hint={r['imprecise_hint']!r}  conf={r['confidence']:.2f}"
            )

    conn.close()
    return 0


# --------------------------------------------------------------------------
# Argparse
# --------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="analyst-days")
    p.add_argument("--db", default=DEFAULT_DB, help="SQLite DB path")

    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--discover", action="store_true",
                      help="Scan EDGAR + Tavily, classify, upsert events")
    mode.add_argument("--status", action="store_true",
                      help="Print DB stats + upcoming events")
    mode.add_argument("--friday-digest", action="store_true",
                      help="Post Friday 'on the radar' digest to #analyst-days")
    mode.add_argument("--conferences-digest", action="store_true",
                      help="Re-seed the conference calendar and post the look-ahead "
                           "to #conferences-industry and #conferences-wall-st")
    mode.add_argument("--conference-briefs", action="store_true",
                      help="Research + post the pre-conference alerts and "
                           "post-conference summaries that are due")
    mode.add_argument("--conference-pins", action="store_true",
                      help="Refresh the pinned overview + inventory bookmark in both "
                           "conference channels")
    mode.add_argument("--monday-digest", action="store_true",
                      help="Post Monday 'forward 30/7' digest to #analyst-days")
    mode.add_argument("--slack-test", action="store_true",
                      help="Post a sanity ping to #analyst-days")
    mode.add_argument("--gcal-test", action="store_true",
                      help="Verify Google Calendar auth + access (no writes)")
    mode.add_argument("--gmail-test", action="store_true",
                      help="Verify Gmail auth (no send) — prints authorized address")
    mode.add_argument("--health-test", action="store_true",
                      help="Post a sample health/v1 heartbeat to #status-reports "
                           "(verifies SLACK_WEBHOOK_STATUS_REPORTS + Block Kit)")
    mode.add_argument("--weekly", action="store_true",
                      help="Cron entry point: discover -> remind -> Monday digest")
    mode.add_argument("--ticktick-test", action="store_true",
                      help="Verify TickTick auth and find/create the Analyst Days list")
    mode.add_argument("--fanout", action="store_true",
                      help="Re-run output fan-out without scanning (retries Slack/Calendar)")
    mode.add_argument("--prune-non-pushable", action="store_true",
                      help="Delete Calendar entries + clear slack_posted_at "
                           "for non-pushable types (e.g. conferences) "
                           "after a policy change. Idempotent.")
    mode.add_argument("--remind", action="store_true",
                      help="Reminder fan-out (T-30 / T-7 / day-of) for confirmed events")
    mode.add_argument("--retire", nargs=3,
                      metavar=("TICKER", "EVENT_TYPE", "START_DATE"),
                      help="Retire an event off the calendar/digests without "
                           "deleting the row, e.g. --retire MRNA rd_day 2026-09-15. "
                           "Deletes its Calendar + TickTick entries and sets a "
                           "terminal status (see --retire-as).")

    p.add_argument("--retire-as", choices=("cancelled", "superseded"),
                   default="cancelled",
                   help="Terminal status for --retire: 'cancelled' (event called "
                        "off) or 'superseded' (replaced by a corrected row). "
                        "Default cancelled.")
    p.add_argument("--reason", default=None,
                   help="Optional note recorded on the retired event")
    p.add_argument("--dry-run", action="store_true",
                   help="No DB writes / no fan-out; prints proposed actions")
    p.add_argument("--no-slack", action="store_true",
                   help="Skip Slack posts even outside --dry-run")
    p.add_argument("--no-gcal", action="store_true",
                   help="Skip Google Calendar posts even outside --dry-run")
    p.add_argument("--no-ticktick", action="store_true",
                   help="Skip TickTick posts even outside --dry-run")
    p.add_argument("--no-email", action="store_true",
                   help="Skip the Gmail digest email (Slack digest still posts)")
    p.add_argument("--resend-email", action="store_true",
                   help="Email the Monday digest even if it already went out this week")
    p.add_argument("--lookback", type=int, default=DEFAULT_LOOKBACK_DAYS,
                   help="EDGAR lookback window in days (default 14)")
    p.add_argument("--tavily-results", type=int, default=5,
                   help="Tavily max_results per ticker")
    p.add_argument("--only", default=None,
                   help="With --conference-briefs: one conference short name, e.g. \"AHA 2026\"")
    p.add_argument("--phase", choices=("pre", "post"), default=None,
                   help="With --conference-briefs: only this phase")
    p.add_argument("--tickers", nargs="*",
                   help="Restrict to these tickers (subset of the scan set)")
    p.add_argument("--limit", type=int, default=0,
                   help="Process at most N tickers (0 = all)")
    return p


def _post_friday_health(
    start: datetime,
    status: str,
    radar_n: Optional[int],
    warning: Optional[str] = None,
) -> None:
    hb = health_mod.Heartbeat(
        status=status,
        cycle=f"{start.date().isoformat()} friday",
        start_time=start,
        end_time=datetime.now(timezone.utc),
        next_expected=f"{_next_expected_weekday(0)} (Monday weekly)",  # Mon=0
        counters=[f"{radar_n} events on radar"] if radar_n is not None else [],
        warnings=[warning] if warning else [],
        run_link=health_mod.run_link_from_env(),
    )
    health_mod.post_health(hb)


def cmd_friday_digest(args: argparse.Namespace) -> int:
    start = datetime.now(timezone.utc)
    db_path = Path(args.db)
    if not db_path.exists():
        # Friday is read-only, so a missing DB cannot damage state -- but since
        # board #456 it is a LOSS signal, not "Monday hasn't seeded it yet": the
        # artifact has existed since 2026-07-06 and Monday's guard now refuses
        # to recreate it. Partial heartbeat, exit clean, name the likely cause.
        print(f"No DB at {db_path} — analyst-days-db artifact not restored "
              "(expired or deleted?); nothing to post.")
        if not args.dry_run:
            _post_friday_health(
                start, "partial", None,
                warning="events.db not restored — analyst-days-db artifact expired or "
                        "lost? Monday's state guard will refuse to start fresh (board #456)",
            )
        return 0
    conn = init_db(args.db)
    try:
        if args.dry_run:
            from src.outputs.slack import _query_radar
            rows = _query_radar(conn, date.today().isoformat())
            print(f"[dry-run] would post Friday radar to #analyst-days "
                  f"({len(rows)} events)")
            return 0
        n = slack_out.post_friday_digest(conn)
        print(f"Friday digest posted to #analyst-days  ({n} events)")
        _post_friday_health(start, "ok", n)
        return 0
    finally:
        conn.close()


def cmd_conferences_digest(args: argparse.Namespace) -> int:
    """Re-seed the conference table, then post the Monday look-ahead to both
    conference channels (#conferences-industry and #conferences-wall-st).

    Re-seeds first, always. `conferences` is a pure projection of the CONFERENCES
    list in src/seed_conferences.py, and unlike `events` it CANNOT rebuild from
    discovery - nothing discovers it. Since events.db is gitignored and lives
    between CI runs as an expiring GitHub Actions artifact, a lost artifact would
    otherwise empty this table silently. The seed is an idempotent upsert.

    Posts with the ClaudeBot token (src/outputs/slack_bot.py). Until 2026-11-17 this
    used a channel webhook that was never created, so the post was skipped every
    week for three months (board #333).
    """
    from src import conference_calendar as cal
    from src.outputs import slack_bot
    from src.seed_conferences import seed as seed_conferences

    added, updated = seed_conferences(args.db, dry_run=args.dry_run)
    print(f"{'[dry-run] ' if args.dry_run else ''}seed: {added} added, {updated} updated")

    conn = init_db(args.db)
    try:
        today = date.today()
        missing = []
        for channel in ("industry", "wallst"):
            text, n = cal.build_weekly(channel, today, conn)
            env = cal.CHANNEL_ENV[channel]
            if args.dry_run:
                print(f"[dry-run] would post the look-ahead to {cal.CHANNEL_NAME[channel]} "
                      f"({n} upcoming, {len(text)} chars)")
                continue
            # An unprovisioned channel is a DEGRADED sub-unit, not an aborted phase:
            # the seed above (the half that cannot be skipped) has already run. Warn,
            # carry the warning into the weekly heartbeat (=> `partial`) and go on,
            # rather than turning one missing secret into a red Monday cron.
            if not slack_bot.configured(env):
                missing.append(f"{cal.CHANNEL_NAME[channel]} ({n} upcoming)")
                continue
            slack_bot.post(env, text, f"Conferences: {n} upcoming")
            print(f"Look-ahead posted to {cal.CHANNEL_NAME[channel]}  ({n} upcoming)")
        if missing:
            warning = (f"{slack_bot.TOKEN_ENV} or a conference channel id not set - seeded "
                       f"the calendar but skipped the post to " + ", ".join(missing))
            # ASCII only: this line lands on a cp1252 console and in CI logs.
            print(f"WARNING: {warning}")
            args.health_conferences_warning = warning
        return 0
    finally:
        conn.close()


def cmd_conference_briefs(args: argparse.Namespace) -> int:
    """Research and post the pre-conference alerts and post-conference summaries
    that are due (src/conference_briefs.py), then heartbeat."""
    from src import conference_briefs as briefs

    start = datetime.now(timezone.utc)
    summary = briefs.run(dry_run=args.dry_run, only=getattr(args, "only", None),
                         phase=getattr(args, "phase", None))
    print(f"conference briefs: {summary}")
    if args.dry_run:
        return 0
    warnings = list(summary["errors"])
    if summary["deferred"]:
        warnings.append("over the per-run limit, left for the next run: "
                        + ", ".join(summary["deferred"]))
    hb = health_mod.Heartbeat(
        status="partial" if summary["errors"] else "ok",
        cycle=f"{start.date().isoformat()} conference-briefs",
        start_time=start,
        end_time=datetime.now(timezone.utc),
        next_expected="next Monday or Thursday (conference briefs)",
        counters=[f"{summary['due']} due", f"{len(summary['posted'])} posted",
                  f"{len(summary['quiet'])} quiet (pre-alert, nothing significant)",
                  f"{len(summary['errors'])} errors"],
        artifacts=summary["posted"],
        warnings=warnings,
        run_link=health_mod.run_link_from_env(),
    )
    health_mod.post_health(hb)
    return 1 if summary["errors"] and not summary["posted"] and not summary["quiet"] else 0


def cmd_conference_pins(args: argparse.Namespace) -> int:
    """Refresh the pinned overview card and the inventory bookmark in both
    conference channels. Run by hand after the coverage or cadence changes."""
    from src import conference_calendar as cal

    for channel in ("industry", "wallst"):
        if args.dry_run:
            print(f"--- {cal.CHANNEL_NAME[channel]} ---")
            print(cal.overview_text(channel).encode("ascii", "replace").decode())
            continue
        ts = cal.refresh_pin(channel)
        mark = cal.refresh_bookmark(channel)
        print(f"{cal.CHANNEL_NAME[channel]}: pinned ts={ts}, bookmark {mark}")
    return 0


DIGEST_EMAILED_WEEK_KEY = "monday_digest_emailed_week"


def _iso_week(d: date) -> str:
    """ISO week label, Monday to Sunday: the scheduled run and any re-run
    before the next Monday share one."""
    year, week, _ = d.isocalendar()
    return f"{year}-W{week:02d}"


def _digest_emailed_week(conn) -> Optional[str]:
    row = conn.execute(
        "SELECT value FROM schema_meta WHERE key = ?", (DIGEST_EMAILED_WEEK_KEY,)
    ).fetchone()
    return row[0] if row else None


def cmd_monday_digest(args: argparse.Namespace) -> int:
    db_path = Path(args.db)
    if not db_path.exists():
        print(f"No DB at {db_path}. Run --discover first.")
        return 1
    conn = init_db(args.db)
    try:
        rc = 0
        # --dry-run is a hard "no external writes" contract — preview only.
        if args.dry_run:
            subject, _body, n30 = digest_mod.render_monday_html(conn)
            print(f"[dry-run] would post Monday digest (Slack + email): "
                  f"{n30} events in 30d — {subject}")
            return 0
        slack_n: Optional[int] = None
        email_failed = False
        # Slack first (the always-on channel). Email is the additive backup.
        if not args.no_slack:
            slack_n = slack_out.post_monday_digest(conn)
            # Add held-event content through the existing Block Kit poster;
            # the established confirmed-event layout stays owned by slack.py.
            for label, url in _held_lines(conn):
                safe_url = url if url.startswith(("https://", "http://")) else ""
                text = label + (f" - <{safe_url}|source>" if safe_url else "")
                slack_out._post({"text": text, "blocks": [{"type": "section", "text": {
                    "type": "mrkdwn", "text": "*Monday Outlook*\n" + text}}]})
            print(f"Monday digest posted to #analyst-days  ({slack_n} events in 30d)")
        else:
            print("Slack skipped (--no-slack)")
        week = _iso_week(date.today())
        if args.no_email:
            print("Email skipped (--no-email)")
        elif (_digest_emailed_week(conn) == week
              and not getattr(args, "resend_email", False)):
            # A second full run in the same week (a manual dispatch after a
            # fix, a re-run) re-sent the whole digest: 2026-12-08 scheduled,
            # 2026-12-09 by hand. Slack still posts; the email goes once.
            print(f"Email skipped: the Monday digest for {week} was already "
                  "emailed (--resend-email sends it again)")
        else:
            try:
                subject, body, n30 = digest_mod.render_monday_html(conn)
                alerts = _held_lines(conn)
                if alerts:
                    body += "<h3>Unconfirmed, check by hand</h3><ul>" + "".join(
                        "<li>" + html.escape(label) + (
                            f' <a href="{html.escape(url, quote=True)}">source</a>'
                            if url.startswith(("https://", "http://")) else "") + "</li>"
                        for label, url in alerts) + "</ul>"
                msg_id = gmail_out.send_html(subject, body)
                print(f"Monday digest emailed ({n30} events in 30d) id={msg_id}")
                # Recorded only AFTER a send that worked, so a failed send is
                # retried by the next run instead of being marked done.
                conn.execute(
                    "INSERT INTO schema_meta(key, value) VALUES(?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (DIGEST_EMAILED_WEEK_KEY, week))
                conn.commit()
            except Exception as exc:  # noqa: BLE001 — surface, don't swallow
                # Email is the backup channel; a failure shouldn't sink the
                # whole digest (Slack already went out), but it MUST be loud.
                print(f"EMAIL DIGEST FAILED: {type(exc).__name__}: {exc}")
                rc = 1
                email_failed = True
        args.health_digest = {"slack_n": slack_n, "email_failed": email_failed}
        return rc
    finally:
        conn.close()


def cmd_gmail_test(args: argparse.Namespace) -> int:
    gmail_out.smoke_test()
    return 0


def cmd_health_test(args: argparse.Namespace) -> int:
    """Post a sample 'ok' heartbeat to #status-reports to verify the webhook +
    Block Kit rendering."""
    now = datetime.now(timezone.utc)
    hb = health_mod.Heartbeat(
        status="ok",
        cycle=f"{now.date().isoformat()} test",
        start_time=now - timedelta(seconds=3),
        end_time=now,
        next_expected="(manual test — no schedule)",
        counters=["health-test ping", "0 errors"],
        warnings=["This is a --health-test ping, not a real run."],
        run_link=health_mod.run_link_from_env(),
    )
    health_mod.post_health(hb)
    print("Health heartbeat posted (or logged locally if webhook unset).")
    return 0


def _run_phase(name: str, fn, args: argparse.Namespace,
               failures: list[tuple[str, str]]) -> int:
    """Run one weekly phase in isolation. Returns its rc, or 1 if it raised.

    This is the MECHANISM behind cmd_weekly's isolation promise. Calling a
    phase bare handles its RETURN CODE, not an EXCEPTION -- which is how a
    `KeyError` inside cmd_discover took out cmd_remind, cmd_monday_digest and
    the health heartbeat on 2026-07-27. The traceback is recorded (not
    swallowed) so the heartbeat can name the phase and carry its tail.
    """
    try:
        return int(fn(args) or 0)
    except Exception:  # noqa: BLE001 -- isolation is the point; recorded below
        tb = traceback.format_exc()
        failures.append((name, tb))
        print(f"PHASE FAILED: {name}", file=sys.stderr)
        print(_ascii(tb), file=sys.stderr)
        return 1


def cmd_weekly(args: argparse.Namespace) -> int:
    """Cron entry point: discover -> remind -> Monday digest, in sequence.

    Each phase opens/closes its own DB connection (the sub-commands do that
    internally). Phases run independently — a failure in one is reported but
    does NOT skip the rest, so a flaky discovery can't suppress reminders or
    the digest. Returns non-zero if ANY phase reported a failure, so the
    workflow's if: failure() alarm + email backup fire.

    Enforced by tests/test_cli_weekly_isolation.py — this docstring used to be
    the only place the promise existed.
    """
    start = datetime.now(timezone.utc)
    args.health_discover = {}
    args.health_remind = {}
    args.health_digest = {}
    failures: list[tuple[str, str]] = []
    rcs: dict[str, int] = {}
    args.health_phase_errors = failures
    args.health_phase_rcs = rcs
    args.health_db_bootstrap = False

    try:
        # Board #456: BEFORE any phase can create the file. The conferences
        # phase calls init_db too, so a guard inside discover alone would still
        # let a run upload a conferences-only DB as the new state. Inside the
        # `try` so a refusal still heartbeats via `finally` (phases not reached)
        # and leaves the crash breadcrumb through main's handler.
        if not args.dry_run and state_guard.require_state(Path(args.db)):
            args.health_db_bootstrap = True
            _conn = init_db(args.db)
            try:
                state_guard.record_bootstrap(_conn)
            finally:
                _conn.close()
        print("===== WEEKLY: discover =====")
        rcs["discover"] = _run_phase("discover", cmd_discover, args, failures)
        print("\n===== WEEKLY: remind =====")
        rcs["remind"] = _run_phase("remind", cmd_remind, args, failures)
        print("\n===== WEEKLY: Monday digest =====")
        rcs["digest"] = _run_phase("digest", cmd_monday_digest, args, failures)
        # Last, and phase-isolated like the rest: it re-seeds the conference
        # table (the only path that rebuilds it — nothing discovers conferences)
        # and posts #conferences. A failure here must not colour the analyst-day
        # phases, and theirs must not skip this.
        print("\n===== WEEKLY: conference calendar =====")
        rcs["conferences"] = _run_phase(
            "conferences", cmd_conferences_digest, args, failures)
    finally:
        # The heartbeat lives in a `finally` so it fires even when the
        # isolation driver ITSELF breaks -- otherwise the one failure mode the
        # isolation cannot catch is also the one with no diagnostics.
        missed = [p for p in WEEKLY_PHASES if p not in rcs]
        if missed:
            tb = traceback.format_exc().rstrip()
            if tb.startswith("NoneType"):  # not unwinding an exception
                tb = "(no active exception)"
            failures.append(
                ("weekly-driver",
                 f"{tb}\nphases not reached: {', '.join(missed)}")
            )
        print("\n===== WEEKLY done ("
              + " ".join(f"{p}={rcs.get(p, 'not-reached')}" for p in WEEKLY_PHASES)
              + ") =====")
        # Skip on dry-run — no external writes.
        if not args.dry_run:
            _post_weekly_health(args, start)

    return 1 if (failures or any(rcs.values())) else 0


def _next_expected_weekday(target_weekday: int) -> str:
    """Label for the next occurrence of `target_weekday` (Mon=0 .. Sun=6),
    i.e. when the next heartbeat is due. Used so a reader spots a missing run."""
    today = date.today()
    delta = (target_weekday - today.weekday()) % 7 or 7
    return (today + timedelta(days=delta)).isoformat()


def _phase_error_text(phase_errors: list[tuple[str, str]]) -> str:
    """Render collected phase tracebacks into the heartbeat's error block.

    HEALTH_REPORTING.md 4.1: code block, last ~20 lines. ASCII-sanitized --
    the BOM that caused the 2026-07-27 abort is IN the traceback text.
    """
    parts: list[str] = []
    for name, tb in phase_errors:
        lines = _ascii(tb).rstrip().splitlines()
        tail = lines[-ERROR_TAIL_LINES:] if lines else ["(empty traceback)"]
        parts.append("\n".join([f"PHASE FAILED: {name}"] + tail))
    return "\n\n".join(parts)


def _phase_error_summary(tb: str) -> str:
    """One ASCII line naming the exception, for the warnings list."""
    lines = [ln for ln in _ascii(tb).rstrip().splitlines() if ln.strip()]
    return lines[-1].strip() if lines else "(no traceback)"


def _post_weekly_health(args: argparse.Namespace, start: datetime) -> None:
    """Build + post the weekly health/v1 heartbeat from the stashed phase
    summaries. Raises (under CI) if the Slack post fails — see health.post_health."""
    d = getattr(args, "health_discover", {}) or {}
    r = getattr(args, "health_remind", {}) or {}
    g = getattr(args, "health_digest", {}) or {}
    phase_errors: list[tuple[str, str]] = list(
        getattr(args, "health_phase_errors", []) or []
    )
    phase_rcs: dict[str, int] = dict(getattr(args, "health_phase_rcs", {}) or {})

    derr = int(d.get("errors", 0))
    rerr = int(r.get("errors", 0))
    reminders_sent = int(r.get("t30", 0)) + int(r.get("t7", 0)) + int(r.get("day_of", 0))
    tickers = int(d.get("tickers_scanned", 0))
    hits = int(d.get("edgar_hits_total", 0)) + int(d.get("tavily_hits_total", 0))
    new = int(d.get("events_inserted", 0))
    merged = int(d.get("events_merged", 0))
    fanned = int(d.get("fanout_slack", 0))
    fan_err = int(d.get("fanout_errors", 0))
    fan_failures = list(d.get("fanout_failures", []) or [])
    retire_candidates = list(d.get("fanout_retired_matches", []) or [])

    warnings: list[str] = []
    status = "ok"
    for key, prefix in (("unverified_claims", "Unverified search claims"),
                        ("held_urgent", "Due within 14 days"),
                        ("source_failures", "Source failures"),
                        ("ticktick_untagged", "TickTick pushed without sector metadata")):
        values = sorted(set(d.get(key, []) or []))
        if values:
            status = "partial"
            # Capped: Slack refuses a section over 3,000 characters, a refused
            # heartbeat reddens the run, and a red run's DB is never restored. A
            # week when 100 company calendars all fail must still post.
            shown = [str(v)[:160] for v in values[:8]]
            more = f"; +{len(values) - 8} more (run log has all)" if len(values) > 8 else ""
            warnings.append(f"{prefix} ({len(values)}): " + "; ".join(shown) + more)
    unreadable = sorted(set(d.get("pages_unreadable", []) or []))
    if unreadable:
        # Named, not an error: a search answer citing a page that will not load is
        # ordinary every week, and it already holds its event at tentative.
        warnings.append(f"cited pages that could not be read ({len(unreadable)}): "
                        + ", ".join(unreadable[:12]) + (" ..." if len(unreadable) > 12 else ""))
    if getattr(args, "health_db_bootstrap", False):
        # A deliberate fresh start must never read as a normal week.
        status = "partial"
        warnings.append("events DB BOOTSTRAPPED fresh this run (bootstrap_db=true): "
                        "history, reminder stamps and Calendar/TickTick ids restart today")
    if fan_err:
        # Degraded, not failed -- see _fan_out_confirmed on why this is not rc 1.
        status = "partial"
        shown = fan_failures[:4]
        more = f" (+{len(fan_failures) - 4} more)" if len(fan_failures) > 4 else ""
        warnings.append(f"fan-out: {fan_err} failure(s) -- " + "; ".join(shown) + more)
    if retire_candidates:
        status = "partial"
        warnings.append("auto-retired after a DB rebuild (a cancelled Calendar entry carries "
                        "their key; undo SQL in events.notes): " + ", ".join(retire_candidates[:6]))
    date_conflicts = list(d.get("date_conflicts", []) or [])
    if date_conflicts:
        # Two sources one day apart were merged as one event. Usually a time
        # zone; sometimes a moved date, which the calendar would now have wrong.
        status = "partial"
        warnings.append("date differs by one day between sources (merged as one event; "
                        "check which is right): " + "; ".join(sorted(set(date_conflicts))[:6]))
    if g.get("email_failed"):
        status = "partial"
        warnings.append("Monday email digest failed (Slack digest posted)")
    if derr:
        status = "partial"
        warnings.append(f"{derr} discovery source error(s) (EDGAR / web search)")
    if d.get("web_fallback_warning"):
        # A backup that works hides a dead primary: the run is healthy, the Mac's Codex
        # pass is not, and nothing else would say so.
        status = "partial"
        warnings.append(str(d["web_fallback_warning"]))
    if rerr:
        status = "partial"
        warnings.append(f"{rerr} reminder post error(s)")
    if tickers == 0:
        # Abnormal-counts rule (HEALTH_REPORTING.md §4.2): the Phase-1 universe
        # is ~22 names, so a 0-ticker scan is never a quiet week — it means the
        # CM scan-set load failed or the discovery phase never stashed its
        # summary. Without this, that failure heartbeats `ok · 0 tickers`.
        status = "partial"
        warnings.append("0 tickers scanned — CM scan-set load failed "
                        "or discovery phase did not run")

    # A phase that reported failure by RETURN CODE is degraded, not aborted.
    # Without this, a phase returning 1 while stashing no error counters
    # heartbeats `ok` — the same truth defect as the 0-ticker case.
    rc_failed = [p for p in WEEKLY_PHASES if phase_rcs.get(p)]
    raised = {name for name, _ in phase_errors}
    rc_only = [p for p in rc_failed if p not in raised]
    if rc_only:
        status = "partial"
        warnings.append(
            "phase(s) reported failure: " + ", ".join(rc_only)
        )

    # The conference phase ran but couldn't post (no webhook yet). The calendar
    # itself is seeded and intact, so this is `partial`, not a failure — but it
    # must appear on every heartbeat until the secret exists, or it becomes the
    # silent skip this repo keeps getting bitten by.
    conf_warning = getattr(args, "health_conferences_warning", "")
    if conf_warning:
        status = "partial"
        warnings.append(conf_warning)

    # A phase EXCEPTION outranks every `partial` above: the run did not merely
    # degrade, a unit of it aborted. This is what `error` is for.
    error_text = ""
    if phase_errors:
        status = "error"
        error_text = _phase_error_text(phase_errors)
        for name, tb in phase_errors:
            warnings.append(f"phase '{name}' raised: {_phase_error_summary(tb)}")

    hb = health_mod.Heartbeat(
        status=status,
        cycle=f"{start.date().isoformat()} weekly",
        start_time=start,
        end_time=datetime.now(timezone.utc),
        next_expected=f"{_next_expected_weekday(4)} (Friday radar)",  # Fri=4
        counters=[
            f"{tickers} tickers · {hits} source hits",
            f"{new} new · {merged} merged · {fanned} fanned to Slack",
            f"{reminders_sent} reminders · {derr + rerr + fan_err} errors",
        ],
        warnings=warnings,
        error_text=error_text,
        run_link=health_mod.run_link_from_env(),
    )
    health_mod.post_health(hb)


def cmd_remind(args: argparse.Namespace) -> int:
    db_path = Path(args.db)
    if not db_path.exists():
        print(f"No DB at {db_path}. Run --discover first.")
        return 1
    conn = init_db(args.db)
    try:
        summary = reminders_mod.run_reminders(
            conn, dry_run=args.dry_run, no_slack=args.no_slack
        )
        print(f"summary: {json.dumps(summary, indent=2)}")
        args.health_remind = summary  # for the weekly heartbeat
        return 1 if summary["errors"] else 0
    finally:
        conn.close()


def cmd_slack_test(args: argparse.Namespace) -> int:
    slack_out.post_test()
    print("Slack sanity ping posted to #analyst-days")
    return 0


def cmd_gcal_test(args: argparse.Namespace) -> int:
    gcal_out.smoke_test()
    return 0


def cmd_ticktick_test(args: argparse.Namespace) -> int:
    ticktick_out.smoke_test()
    return 0


def cmd_fanout(args: argparse.Namespace) -> int:
    db_path = Path(args.db)
    if not db_path.exists():
        print(f"No DB at {db_path}.")
        return 1
    conn = init_db(args.db)
    try:
        result = _fan_out_confirmed(conn, args)
        print(f"summary: {json.dumps(result, indent=2)}")
        # Manual re-run: an operator is watching, so a failure IS the result.
        # cmd_discover deliberately returns 0 on the same condition (see
        # _fan_out_confirmed) -- this asymmetry is intended, not an oversight.
        return 1 if result.get("fanout_errors") else 0
    finally:
        conn.close()


def cmd_prune_non_pushable(args: argparse.Namespace) -> int:
    """Clean up Calendar entries (and reset slack_posted_at) for events
    whose event_type is no longer in PUSHABLE_EVENT_TYPES.

    Use after a policy change — e.g. when conferences moved from pushable
    to tracked-only.
    """
    db_path = Path(args.db)
    if not db_path.exists():
        print(f"No DB at {db_path}.")
        return 1
    conn = init_db(args.db)
    try:
        type_placeholders = ",".join(["?"] * len(PUSHABLE_EVENT_TYPES))
        pushable_types = sorted(PUSHABLE_EVENT_TYPES)
        # Find non-pushable events that have artifacts attached.
        rows = conn.execute(
            f"SELECT id, ticker, event_type, calendar_event_id, slack_posted_at "
            f"FROM events WHERE event_type NOT IN ({type_placeholders}) "
            "AND (calendar_event_id IS NOT NULL OR slack_posted_at IS NOT NULL) "
            "ORDER BY id",
            pushable_types,
        ).fetchall()

        if not rows:
            print("Nothing to prune.")
            return 0

        gcal_service = None
        gcal_deleted = 0
        slack_cleared = 0
        for r in rows:
            print(f"  {r['ticker']:6}  {r['event_type']:14}  "
                  f"gcal={'Y' if r['calendar_event_id'] else 'N'}  "
                  f"slack_posted={'Y' if r['slack_posted_at'] else 'N'}")
            if r["calendar_event_id"]:
                if gcal_service is None:
                    try:
                        gcal_service = gcal_out.get_service()
                    except Exception as exc:
                        print(f"    Calendar auth failed: {exc}")
                        gcal_service = False
                if gcal_service:
                    if gcal_out.delete_calendar_event(gcal_service, conn, r["id"]):
                        gcal_deleted += 1
                        print("    -> deleted from Calendar")
        # Wipe slack_posted_at on all non-pushable rows in one shot
        slack_cleared = conn.execute(
            f"UPDATE events SET slack_posted_at = NULL "
            f"WHERE event_type NOT IN ({type_placeholders}) "
            "AND slack_posted_at IS NOT NULL",
            pushable_types,
        ).rowcount
        conn.commit()
        print(f"\nPruned {gcal_deleted} calendar event(s); "
              f"cleared slack_posted_at on {slack_cleared} row(s).")
        print("Note: Slack messages already in #analyst-days history can't be "
              "deleted via webhook. Delete manually or ignore.")
        return 0
    finally:
        conn.close()


def cmd_retire(args: argparse.Namespace) -> int:
    """Retire one event to a terminal state (cancelled/superseded) and tear down
    its Calendar + TickTick artifacts. Use to fix a wrong-date confirm without
    losing provenance. Slack pings already posted can't be unsent (webhook)."""
    ticker, event_type, start_date = (s.strip() for s in args.retire)
    ticker = ticker.upper()
    db_path = Path(args.db)
    if not db_path.exists():
        print(f"No DB at {db_path}.")
        return 1
    conn = init_db(args.db)
    try:
        row = find_event(conn, ticker, event_type, start_date)
        if row is None:
            print(f"No event found for {ticker} {event_type} {start_date}.")
            return 1
        if row["status"] in ("cancelled", "superseded"):
            print(f"Event {ticker} {event_type} {start_date} is already "
                  f"{row['status']}; nothing to do.")
            return 0

        print(f"Retiring {ticker} {event_type} {start_date} "
              f"(status {row['status']} -> {args.retire_as})")
        if args.dry_run:
            print("[dry-run] no DB writes / no Calendar / no TickTick teardown")
            return 0

        # Tear down Calendar entry
        if row["calendar_event_id"] and not args.no_gcal:
            try:
                if gcal_out.delete_calendar_event(
                    gcal_out.get_service(), conn, row["id"]
                ):
                    print("  -> deleted Calendar entry")
            except Exception as exc:
                print(f"  Calendar teardown failed (continuing): {exc}")

        # Tear down TickTick task
        if row["ticktick_task_id"] and not args.no_ticktick:
            try:
                list_id = ticktick_out.find_or_create_list()
                if ticktick_out.delete_task(list_id, row["ticktick_task_id"]):
                    conn.execute(
                        "UPDATE events SET ticktick_task_id = NULL WHERE id = ?",
                        (row["id"],),
                    )
                    conn.commit()
                    print("  -> deleted TickTick task")
            except Exception as exc:
                print(f"  TickTick teardown failed (continuing): {exc}")

        retire_event(conn, row["id"], new_status=args.retire_as, reason=args.reason)
        print(f"Retired ({args.retire_as}). It will drop off digests/exports "
              "on the next run.")
        return 0
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    _clear_crash_breadcrumb()
    args = build_parser().parse_args(argv)
    if args.discover:
        return cmd_discover(args)
    if args.status:
        return cmd_status(args)
    if args.friday_digest:
        return cmd_friday_digest(args)
    if args.conferences_digest:
        return cmd_conferences_digest(args)
    if args.conference_briefs:
        return cmd_conference_briefs(args)
    if args.conference_pins:
        return cmd_conference_pins(args)
    if args.monday_digest:
        return cmd_monday_digest(args)
    if args.slack_test:
        return cmd_slack_test(args)
    if args.gcal_test:
        return cmd_gcal_test(args)
    if args.gmail_test:
        return cmd_gmail_test(args)
    if args.health_test:
        return cmd_health_test(args)
    if args.weekly:
        return cmd_weekly(args)
    if args.ticktick_test:
        return cmd_ticktick_test(args)
    if args.fanout:
        return cmd_fanout(args)
    if args.prune_non_pushable:
        return cmd_prune_non_pushable(args)
    if args.remind:
        return cmd_remind(args)
    if args.retire:
        return cmd_retire(args)
    return 1


if __name__ == "__main__":
    # Any abort that never reaches a heartbeat leaves `.health/crash.txt` for
    # the workflows' `if: always()` fallback to tail. Three distinguishable
    # shapes result: a phase exception (caught by _run_phase -> a real
    # heartbeat), a post-heartbeat crash (`.health/posted` present, fallback
    # skips), and a pre-main crash (no crash.txt -- the generic message, which
    # is now itself the diagnosis: we died before this handler was installed).
    try:
        _rc = main()
    except BaseException:  # noqa: BLE001 -- breadcrumb, then re-raise verbatim
        _write_crash_breadcrumb()
        raise
    sys.exit(_rc)
