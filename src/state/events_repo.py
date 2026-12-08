"""
Repository functions for events + event_sources.

Dedup rule: a candidate event is a duplicate if (ticker, event_type, start_date)
already exists, or (marquee types, forward mode) if the same ticker already has
a live marquee row on that date or one day either side -- see find_sibling_event.
On duplicate, source authority and excerpts are refreshed without losing prior
evidence, and last_seen_at is bumped. Confidence is taken as the
max of stored vs. incoming.

Confidence thresholds are per-event-type:
  - investor / analyst / R&D / capital markets days: 0.85 (high bar; these are
    headline events that drive prep and shouldn't be auto-confirmed on weak
    signal)
  - conferences: 0.70 (consistently rated lower because Tavily snippets are
    the typical signal — failure mode is an extra calendar entry, not a
    wrong-date confirmation)
  - default for unknown types: 0.80
"""
from __future__ import annotations

import sqlite3
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Optional


EVENT_TYPE_THRESHOLDS: dict[str, float] = {
    "investor_day": 0.85,
    "analyst_day": 0.85,
    "rd_day": 0.85,
    "capital_markets_day": 0.85,
    "conference": 0.70,
}
DEFAULT_CONFIDENCE_THRESHOLD = 0.80


# Event types that get pushed to Slack / Google Calendar / TickTick.
# Conferences are intentionally excluded — we track them in the DB (visible
# via --status) but they don't generate per-event pings, calendar entries,
# or digest table rows. The user's view: only analyst-style days drive prep.
PUSHABLE_EVENT_TYPES: set[str] = {
    "investor_day",
    "analyst_day",
    "rd_day",
    "capital_markets_day",
}


def is_pushable(event_type: str) -> bool:
    return event_type in PUSHABLE_EVENT_TYPES


# Source-sensitive confirmation bar: a marquee (pushable) event may only
# auto-confirm if it has at least one AUTHORITATIVE source — an 8-K, a company
# IR page, a press release, or a manual entry. A generic web hit (TAVILY_HIT —
# i.e. not on the company's own IR domain and not a PR wire) is too weak to
# single-source-confirm a prep-driving event; it stays tentative until an
# authoritative source corroborates. Conferences (tracked-only, never fanned
# out) are exempt — Tavily snippets are their normal signal.
AUTHORITATIVE_SOURCE_TYPES: set[str] = {"8K", "IR_PAGE", "PRESS_RELEASE", "MANUAL"}


def _is_authoritative(source_type: Optional[str]) -> bool:
    return source_type in AUTHORITATIVE_SOURCE_TYPES


def event_has_authoritative_source(conn: sqlite3.Connection, event_id: int) -> bool:
    placeholders = ",".join(["?"] * len(AUTHORITATIVE_SOURCE_TYPES))
    row = conn.execute(
        f"SELECT 1 FROM event_sources WHERE event_id = ? "
        f"AND source_type IN ({placeholders}) LIMIT 1",
        (event_id, *sorted(AUTHORITATIVE_SOURCE_TYPES)),
    ).fetchone()
    return row is not None


def threshold_for(event_type: str) -> float:
    return EVENT_TYPE_THRESHOLDS.get(event_type, DEFAULT_CONFIDENCE_THRESHOLD)


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _today_iso() -> str:
    return date.today().isoformat()


@dataclass
class CandidateSource:
    source_type: str          # 8K | IR_PAGE | PRESS_RELEASE | TAVILY_HIT | MANUAL
    source_url: Optional[str] = None
    source_excerpt: Optional[str] = None
    accession_no: Optional[str] = None


@dataclass
class CandidateEvent:
    ticker: str
    company_name: Optional[str]
    event_type: str            # investor_day | analyst_day | rd_day | capital_markets_day | conference
    start_date: Optional[str]  # ISO YYYY-MM-DD; None if fully imprecise
    end_date: Optional[str] = None
    multi_day: bool = False
    date_imprecise: bool = False
    imprecise_hint: Optional[str] = None
    confidence: float = 0.0
    # Whether the precise start_date was found in the RAW source text (not the
    # classifier's rationale). A precise, high-confidence event whose date isn't
    # grounded stays tentative — see src/discovery/date_grounding.py and the
    # "date-grounding gate" notes in CLAUDE.md.
    date_grounded: bool = False
    sources: list[CandidateSource] = field(default_factory=list)


def find_event(
    conn: sqlite3.Connection,
    ticker: str,
    event_type: str,
    start_date: Optional[str],
) -> Optional[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM events WHERE ticker = ? AND event_type = ? "
        "AND ((? IS NULL AND start_date IS NULL) OR start_date = ?) LIMIT 1",
        (ticker, event_type, start_date, start_date),
    ).fetchone()


# Statuses a sibling match never merges into: the first two are retired rows,
# the third belongs to the past-events backfill.
_SIBLING_DEAD_STATUSES = ("cancelled", "superseded", "historical")


def find_sibling_event(
    conn: sqlite3.Connection,
    ticker: str,
    start_date: str,
) -> Optional[sqlite3.Row]:
    """A live marquee row for `ticker` on `start_date` or one day either side.

    One company holds one marquee day at a time. Two rows that differ only in
    type (LLY's "Innovation Day" filed as an R&D Day and again as an Investor
    Day, 2026-12-07) or by one day (TAK's Capital Markets Day: 10 December in
    New York, 11 December in Tokyo) are the same event, and each extra row is a
    second Calendar entry, TickTick task and set of reminders. The same day is
    preferred over an adjacent one, then the oldest row.
    """
    types = sorted(PUSHABLE_EVENT_TYPES)
    return conn.execute(
        "SELECT * FROM events WHERE ticker = ? "
        f"AND event_type IN ({','.join('?' * len(types))}) "
        f"AND status NOT IN ({','.join('?' * len(_SIBLING_DEAD_STATUSES))}) "
        "AND start_date IS NOT NULL "
        "AND start_date BETWEEN date(?, '-1 day') AND date(?, '+1 day') "
        "ORDER BY (start_date != ?) ASC, id ASC LIMIT 1",
        (ticker, *types, *_SIBLING_DEAD_STATUSES, start_date, start_date, start_date),
    ).fetchone()


def upsert_event(
    conn: sqlite3.Connection,
    candidate: CandidateEvent,
    confidence_threshold: Optional[float] = None,
    today_iso: Optional[str] = None,
    historical: bool = False,
) -> tuple[int, str, bool]:
    """Insert or merge a candidate event.

    `historical=True` is the past-events mode (Phase 4 backfill, 2026-11-14). It
    replaces `confirmed` with `historical` as the only status a row can be promoted
    to, and inverts the date test: the row must be strictly BEFORE `today_iso`. The
    other three bars are the same ones `confirmed` needs -- precise date, grounded
    in raw source text, confidence at the per-type threshold, authoritative source
    for a pushable type. A row that misses any of them is stored `discovered`
    (never `tentative`: that status is what the Friday radar lists). In this mode a
    row can never come out `confirmed`, so nothing it writes is a fan-out candidate
    (`_fanout_candidates` selects the confirmed family AND `start_date >= today`),
    and an existing row in any other state than discovered / tentative is left as
    it is. Default False: the forward-looking behaviour, unchanged.

    `confidence_threshold` defaults to the per-event-type threshold from
    EVENT_TYPE_THRESHOLDS; pass an explicit value to override (mostly useful
    in tests).

    `today_iso` (ISO YYYY-MM-DD) is the past-date backstop reference — a precise
    date strictly before it never auto-confirms (the calendar/fan-out surfaces
    are forward-looking; confirming a past date would fan a grounded-but-stale
    row out to Slack/Calendar/TickTick). Defaults to today.

    Returns (event_id, status, is_new) where:
      - event_id: int
      - status: the resulting events.status value
      - is_new: True if this insert created a new event row, False on merge
    """
    now = _utcnow()
    today = today_iso or _today_iso()
    threshold = (
        confidence_threshold
        if confidence_threshold is not None
        else threshold_for(candidate.event_type)
    )
    existing = find_event(
        conn, candidate.ticker, candidate.event_type, candidate.start_date
    )
    if candidate.start_date is None and (candidate.imprecise_hint or "").startswith(CLAIM_PREFIX):
        # NULL-date claims can recur in later years. A retired placeholder from
        # last year's event must not swallow this year's different dated hint.
        existing = conn.execute(
            "SELECT * FROM events WHERE ticker=? AND event_type=? AND start_date IS NULL "
            "AND imprecise_hint=? ORDER BY id DESC LIMIT 1",
            (candidate.ticker, candidate.event_type, candidate.imprecise_hint)).fetchone()
    # No row under this exact (type, date): before inserting, look for the same
    # marquee day already stored under another type or one day off, and merge
    # into it. The stored row keeps its own type and date (it has already been
    # fanned out); what the new source said goes into `notes`, because a one-day
    # difference can also be a real date change and must stay visible.
    # Source-sensitive bar (pushable types only): a marquee event needs an
    # authoritative source to confirm; a generic Tavily-only hit stays tentative.
    requires_auth = is_pushable(candidate.event_type)
    cand_auth = any(_is_authoritative(s.source_type) for s in candidate.sources)

    sibling_note: Optional[str] = None
    if (
        existing is None
        and not historical
        and is_pushable(candidate.event_type)
        and candidate.start_date
        and not candidate.date_imprecise
    ):
        existing = find_sibling_event(conn, candidate.ticker, candidate.start_date)
        if existing is not None:
            was = f"{existing['event_type']} {existing['start_date']}"
            if (
                existing["status"] in ("discovered", "tentative")
                and candidate.date_grounded
                and cand_auth
                and candidate.confidence >= threshold
            ):
                # The stored row was never confirmed, so nothing was fanned out
                # under its date or type, and the candidate would confirm on its
                # own. Its date and type win: the company's calendar saying the 8th
                # must not confirm a search's unconfirmed guess of the 9th.
                # (No row holds the candidate's exact key: find_event said so.)
                conn.execute(
                    "UPDATE events SET event_type = ?, start_date = ?, end_date = NULL, "
                    "multi_day = 0, date_grounded = 0 WHERE id = ?",
                    (candidate.event_type, candidate.start_date, existing["id"]))
                existing = conn.execute("SELECT * FROM events WHERE id = ?",
                                        (existing["id"],)).fetchone()
                sibling_note = (f"re-dated/retyped: was unconfirmed {was}; a grounded "
                                f"authoritative source gives {candidate.event_type} "
                                f"{candidate.start_date}")
            else:
                sibling_note = (
                    f"merged: a source gives {candidate.event_type} "
                    f"{candidate.start_date}; kept as {was}"
                )

    # Past-date backstop: a precise date strictly in the past must never confirm.
    not_past = bool(candidate.start_date) and candidate.start_date >= today

    # A source for a DIFFERENT date than the stored row's lends it nothing: not its
    # grounding, not its confidence, not its authority. Otherwise an 8-K or a
    # company calendar that says the 8th would confirm a row stored on the 9th.
    same_date = existing is not None and existing["start_date"] == candidate.start_date
    if existing is not None and not same_date:
        for src in candidate.sources:
            # Stored non-authoritative too, so recompute_statuses cannot promote on it.
            if _is_authoritative(src.source_type):
                src.source_type = "TAVILY_HIT"

    if existing:
        new_confidence = max(existing["confidence"] or 0.0,
                             candidate.confidence if same_date else 0.0)
        new_status = existing["status"]
        # Grounding is sticky + accretive: once any source has grounded the
        # date, it stays grounded; a new corroborating source can also flip a
        # previously-ungrounded event to grounded.
        new_grounded = bool(existing["date_grounded"]) or (same_date and candidate.date_grounded)
        # Authoritative-source presence is likewise accretive across sources.
        has_auth = (cand_auth and same_date) or event_has_authoritative_source(conn, existing["id"])
        # Promote on merge: discovered/tentative -> confirmed when the combined
        # confidence clears the per-type bar AND the date is precise AND grounded
        # in raw source text (wrong-date guard) AND, for pushable types, backed by
        # an authoritative source (weak-source guard).
        if historical:
            if (
                existing["status"] in ("discovered", "tentative")
                and not candidate.date_imprecise
                and candidate.start_date
                and candidate.start_date < today
                and new_confidence >= threshold
                and new_grounded
                and (not requires_auth or has_auth)
            ):
                new_status = "historical"
        elif (
            existing["status"] in ("discovered", "tentative")
            and not candidate.date_imprecise
            and candidate.start_date
            and not_past
            and new_confidence >= threshold
            and new_grounded
            and (not requires_auth or has_auth)
        ):
            new_status = "confirmed"

        conn.execute(
            "UPDATE events SET last_seen_at = ?, confidence = ?, status = ?, "
            "company_name = COALESCE(?, company_name), "
            "end_date = COALESCE(?, end_date), "
            "multi_day = ?, "
            "imprecise_hint = COALESCE(?, imprecise_hint), "
            "date_grounded = ?, "
            "confirmed_at = COALESCE(confirmed_at, ?) "
            "WHERE id = ?",
            (
                now,
                new_confidence,
                new_status,
                candidate.company_name,
                candidate.end_date,
                int(candidate.multi_day or existing["multi_day"]),
                candidate.imprecise_hint,
                int(new_grounded),
                now if new_status == "confirmed" else None,
                existing["id"],
            ),
        )
        event_id = int(existing["id"])
        is_new = False
        if sibling_note and sibling_note not in (existing["notes"] or ""):
            conn.execute(
                "UPDATE events SET notes = TRIM(COALESCE(notes || char(10), '') || ?) "
                "WHERE id = ?",
                (f"[{now}] {sibling_note}", event_id),
            )
    else:
        precise = not candidate.date_imprecise and bool(candidate.start_date)
        auth_ok = (not requires_auth) or cand_auth
        if historical:
            if (
                precise
                and candidate.start_date < today
                and candidate.confidence >= threshold
                and candidate.date_grounded
                and auth_ok
            ):
                status = "historical"
            else:
                status = "discovered"
        elif not precise:
            status = "tentative"
        elif (
            candidate.confidence >= threshold
            and candidate.date_grounded
            and auth_ok
            and not_past
        ):
            status = "confirmed"
        elif candidate.confidence >= threshold:
            # Precise + high confidence, but held at tentative (radar-only)
            # because EITHER the date isn't grounded in raw source text (likely a
            # mis-transcribed date) OR the only source is a generic web hit that
            # can't single-source-confirm a prep-driving event OR the date is
            # already in the past (nothing to prep for). A grounded, authoritative,
            # still-future corroboration later promotes it.
            status = "tentative"
        else:
            status = "discovered"

        cur = conn.execute(
            "INSERT INTO events ("
            "ticker, company_name, event_type, start_date, end_date, "
            "multi_day, date_imprecise, imprecise_hint, status, confidence, "
            "date_grounded, first_seen_at, last_seen_at, confirmed_at) VALUES "
            "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                candidate.ticker,
                candidate.company_name,
                candidate.event_type,
                candidate.start_date,
                candidate.end_date,
                int(bool(candidate.multi_day)),
                int(bool(candidate.date_imprecise)),
                candidate.imprecise_hint,
                status,
                candidate.confidence,
                int(bool(candidate.date_grounded)),
                now,
                now,
                now if status == "confirmed" else None,
            ),
        )
        event_id = int(cur.lastrowid)
        new_status = status
        is_new = True

    for src in candidate.sources:
        # Source rows are deduped by (event_id, source_url). NULL urls are
        # always inserted (we shouldn't have many).
        if src.source_url is None:
            conn.execute(
                "INSERT INTO event_sources ("
                "event_id, source_type, source_url, source_excerpt, "
                "accession_no, retrieved_at) VALUES (?, ?, NULL, ?, ?, ?)",
                (event_id, src.source_type, src.source_excerpt,
                 src.accession_no, now),
            )
        else:
            conn.execute(
                "INSERT INTO event_sources ("
                "event_id, source_type, source_url, source_excerpt, "
                "accession_no, retrieved_at) VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(event_id, source_url) DO UPDATE SET "
                "source_type = CASE WHEN excluded.source_type IN ('8K','IR_PAGE','PRESS_RELEASE','MANUAL') "
                "THEN excluded.source_type ELSE event_sources.source_type END, "
                "source_excerpt = CASE WHEN COALESCE(excluded.source_excerpt, '') = '' "
                "OR INSTR(COALESCE(event_sources.source_excerpt, ''), excluded.source_excerpt) > 0 "
                "THEN event_sources.source_excerpt ELSE "
                "TRIM(COALESCE(event_sources.source_excerpt || char(10), '') || excluded.source_excerpt) END, "
                "accession_no = COALESCE(excluded.accession_no, event_sources.accession_no), "
                "retrieved_at = excluded.retrieved_at",
                (event_id, src.source_type, src.source_url,
                 src.source_excerpt, src.accession_no, now),
            )

    # When a precise-dated row exists for this (ticker, event_type), retire any
    # leftover imprecise NULL-date sibling ("Q3 2026") — its concrete date has
    # now arrived, so the placeholder would otherwise linger and double-show on
    # the Friday Radar. Superseded rows drop off the radar + export.
    if candidate.start_date:
        _supersede_imprecise_null_siblings(
            conn, candidate.ticker, candidate.event_type, keep_id=event_id,
            precise_date=candidate.start_date,
        )

    conn.commit()
    return event_id, new_status, is_new


def _supersede_imprecise_null_siblings(
    conn: sqlite3.Connection,
    ticker: str,
    event_type: str,
    keep_id: int,
    precise_date: Optional[str] = None,
) -> int:
    """Retire (status=superseded) any NULL-start_date rows for the same
    (ticker, event_type) — the imprecise placeholders a now-precise row replaces.

    Skips already-terminal rows and never touches the row being kept. Returns the
    count retired. Does not commit (the caller commits)."""
    rows = conn.execute(
        "SELECT id, imprecise_hint FROM events WHERE ticker = ? AND event_type = ? "
        "AND start_date IS NULL AND id != ? "
        "AND status NOT IN ('cancelled', 'superseded')",
        (ticker, event_type, keep_id),
    ).fetchall()
    now = _utcnow()
    for r in rows:
        hint = r["imprecise_hint"] or ""
        if hint.startswith(CLAIM_PREFIX) and precise_date and hint != CLAIM_PREFIX + precise_date:
            continue
        stamp = f"[{now}] retired -> superseded: superseded by precise-dated row"
        conn.execute(
            "UPDATE events SET status = 'superseded', "
            "notes = TRIM(COALESCE(notes || char(10), '') || ?) "
            "WHERE id = ?",
            (stamp, r["id"]),
        )
    return len(rows)


def upcoming_events(
    conn: sqlite3.Connection,
    today_iso: str,
    horizon_days: int = 30,
) -> list[sqlite3.Row]:
    """Return confirmed events between today and today+horizon_days, ordered."""
    return conn.execute(
        "SELECT * FROM events WHERE status IN ('confirmed','reminded_30','reminded_7','day_of') "
        "AND start_date >= ? AND start_date <= date(?, ? || ' days') "
        "ORDER BY start_date ASC",
        (today_iso, today_iso, f"+{int(horizon_days)}"),
    ).fetchall()


def tentative_events(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM events WHERE status = 'tentative' "
        "ORDER BY ticker ASC"
    ).fetchall()


def event_sources(conn: sqlite3.Connection, event_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM event_sources WHERE event_id = ? ORDER BY retrieved_at ASC",
        (event_id,),
    ).fetchall()


def ranked_sources(conn: sqlite3.Connection, event_id: int) -> list[sqlite3.Row]:
    """The confirming document first, followed by all other preserved sources."""
    rank = {"8K": 0, "IR_PAGE": 1, "PRESS_RELEASE": 1, "MANUAL": 2}
    return sorted(event_sources(conn, event_id), key=lambda s: rank.get(s["source_type"], 3))


CLAIM_PREFIX = "Unverified search claim: "


def held_event_date(row) -> Optional[str]:
    raw = row["start_date"]
    if not raw:
        hint = row["imprecise_hint"] or ""
        if hint.startswith(CLAIM_PREFIX):
            raw = hint[len(CLAIM_PREFIX):]
    if not raw or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        return None
    try:
        return date.fromisoformat(raw).isoformat()
    except ValueError:
        return None


def held_marquee_events(conn: sqlite3.Connection, today_iso: Optional[str] = None,
                        horizon_days: Optional[int] = None) -> list[sqlite3.Row]:
    """Dated holds, including unverified date hints, never a fan-out query."""
    rows = conn.execute(
        "SELECT * FROM events WHERE status IN ('tentative','discovered') "
        "ORDER BY ticker, id").fetchall()
    out = []
    today = today_iso or _today_iso()
    for row in rows:
        day = held_event_date(row)
        if not is_pushable(row["event_type"]) or not day:
            continue
        if day < today:
            # A hold whose day has passed can no longer be confirmed or prepared
            # for. Rechecking it weekly for ever kept the heartbeat `partial` and
            # grew the EDGAR window without bound.
            continue
        if horizon_days is not None:
            delta = (date.fromisoformat(day) - date.fromisoformat(today_iso or _today_iso())).days
            if not 0 <= delta <= horizon_days:
                continue
        out.append(row)
    return out


def recompute_statuses(
    conn: sqlite3.Connection, today_iso: Optional[str] = None
) -> int:
    """Walk all events and promote discovered/tentative -> confirmed where
    the stored confidence + per-type threshold now warrants it.

    Idempotent. Promotion-only (never demotes) so events that have already
    been fanned out stay confirmed even if you tighten thresholds later.
    A precise date strictly before `today_iso` (defaults to today) is never
    promoted — the past-date backstop, mirroring upsert_event.

    Returns count of events promoted.
    """
    now = _utcnow()
    today = today_iso or _today_iso()
    rows = conn.execute(
        "SELECT id, event_type, confidence, status, start_date, date_imprecise, "
        "date_grounded "
        "FROM events WHERE status IN ('discovered','tentative')"
    ).fetchall()
    promoted = 0
    for r in rows:
        threshold = threshold_for(r["event_type"])
        precise = bool(r["start_date"]) and not r["date_imprecise"]
        not_past = bool(r["start_date"]) and r["start_date"] >= today
        grounded = bool(r["date_grounded"])
        auth_ok = (not is_pushable(r["event_type"])) or \
            event_has_authoritative_source(conn, r["id"])
        if precise and not_past and grounded and auth_ok \
                and (r["confidence"] or 0.0) >= threshold:
            conn.execute(
                "UPDATE events SET status = 'confirmed', "
                "confirmed_at = COALESCE(confirmed_at, ?) "
                "WHERE id = ?",
                (now, r["id"]),
            )
            promoted += 1
    if promoted:
        conn.commit()
    return promoted


def mark_status(
    conn: sqlite3.Connection, event_id: int, new_status: str, ts_field: str | None = None
) -> None:
    if ts_field:
        conn.execute(
            f"UPDATE events SET status = ?, {ts_field} = ? WHERE id = ?",
            (new_status, _utcnow(), event_id),
        )
    else:
        conn.execute(
            "UPDATE events SET status = ? WHERE id = ?", (new_status, event_id)
        )
    conn.commit()


_RETIRE_STATUSES = ("cancelled", "superseded")


def retire_event(
    conn: sqlite3.Connection,
    event_id: int,
    new_status: str = "cancelled",
    reason: Optional[str] = None,
) -> bool:
    """Retire an event to a terminal state without deleting the row.

    Use this to fix a wrong-date confirm (`superseded`) or record that an event
    was called off (`cancelled`) while preserving provenance. recompute_statuses()
    never reconsiders these rows, and the export filter hides them, so a retired
    event drops off the calendar/digest surfaces on the next fan-out/export.
    The Calendar/TickTick entries themselves are removed by the caller (see
    cmd_retire) — this only updates DB state.

    Returns True if a row was updated.
    """
    if new_status not in _RETIRE_STATUSES:
        raise ValueError(
            f"retire status must be one of {_RETIRE_STATUSES}, got {new_status!r}"
        )
    stamp = f"[{_utcnow()}] retired -> {new_status}"
    if reason:
        stamp += f": {reason}"
    cur = conn.execute(
        "UPDATE events SET status = ?, "
        "notes = TRIM(COALESCE(notes || char(10), '') || ?) "
        "WHERE id = ?",
        (new_status, stamp, event_id),
    )
    conn.commit()
    return cur.rowcount > 0
