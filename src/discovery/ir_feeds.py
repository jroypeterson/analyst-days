"""The company's own events calendar, read as data, for every mapped name.

Why this exists (2026-12-08): Avantor's Investor Day sat on its investor site's
events calendar for weeks with the date, a webcast link and an invitation. The page
is drawn by script, so a plain fetch saw no text, the search model's answer could
not be checked against it, and the event reached nobody. The same site serves that
calendar as JSON. JP: *"figure out how to confirm the event from the company before
the day happens and then use that to confirm the day."*

So this is a PRIMARY source, polled every run for every company in
`ir_event_feeds.json`, not a corroboration step for something a search found first.
One request per company; no model reads the answer:

- a title that names a marquee day outright (`company_sources.event_title_kind` ->
  strict) becomes a candidate typed and dated by code, with the company page as its
  source. The date still has to pass the date-grounding gate against the feed's text.
- a title that might be one (loose) goes to the classifier as a company-page hit.
- past strict events are history: "when did they last hold one".

The map is built by `scripts/build_ir_feed_map.py` and committed. A mapped feed that
cannot be read is a named error every run, never "no events".
"""
from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from src.discovery import company_sources

_REPO = Path(__file__).resolve().parents[2]
FEED_MAP_PATH = Path(__file__).with_name("ir_event_feeds.json")
HISTORY_PATH = _REPO / "exports" / "company_event_history.json"
WORKERS = 6
BUDGET_SECONDS = 600


@dataclass
class FeedScan:
    strict: dict[str, list[dict]] = field(default_factory=dict)      # upcoming, typed by code
    loose_hits: dict[str, list[dict]] = field(default_factory=dict)  # upcoming, for the classifier
    history: dict[str, list[dict]] = field(default_factory=dict)     # past, typed by code
    errors: list[str] = field(default_factory=list)
    mapped: int = 0
    read: int = 0


def load_feed_map(path: Path | None = None) -> dict[str, dict]:
    """{ticker: {"feed": "https://ir.example.com", "platform": "q4"}}; {} if absent."""
    path = path or FEED_MAP_PATH
    if not path.exists():
        return {}
    doc = json.loads(path.read_text(encoding="utf-8"))
    feeds = doc.get("feeds")
    if doc.get("schema_version") != 1 or not isinstance(feeds, dict):
        raise ValueError(f"{path.name}: unknown schema")
    return feeds


def scan_feeds(universe, today: date, feed_map: dict[str, dict] | None = None) -> FeedScan:
    feed_map = load_feed_map() if feed_map is None else feed_map
    scan = FeedScan()
    today_iso = today.isoformat()
    todo = []
    for company in universe:
        entry = feed_map.get(company.ticker)
        if not entry:
            continue
        scan.mapped += 1
        feed = entry.get("feed") or ""
        # The map is a committed file; a host that is not the company's own would turn
        # someone else's calendar into this company's confirmation.
        if entry.get("platform") != "q4" or not company_sources.own_url(feed, company):
            scan.errors.append(f"{company.ticker} events feed: mapped host is not this "
                               f"company's own Q4 site ({feed})")
            continue
        todo.append((company, feed))

    def read(job):
        company, feed = job
        if time.monotonic() > deadline:
            return company, feed, None, "not reached inside the time budget"
        try:
            return company, feed, company_sources.q4_events(feed, company), ""
        except Exception as exc:
            return company, feed, None, str(exc)

    # One request each, to different hosts, a few at a time. The budget keeps a week
    # of slow or blocked sites from eating the job's 75 minutes: what is not reached
    # is a named error, like any other unread calendar.
    deadline = time.monotonic() + BUDGET_SECONDS
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        results = list(pool.map(read, todo))
    for company, feed, events, problem in results:
        if events is None:
            scan.errors.append(f"{company.ticker} events feed {feed}: {problem}")
            continue
        scan.read += 1
        for event in events:
            kind, etype = company_sources.event_title_kind(event["title"])
            if not kind:
                continue
            upcoming = event["start"] >= today_iso
            if kind == "strict" and upcoming:
                scan.strict.setdefault(company.ticker, []).append({**event, "event_type": etype})
            elif kind == "strict":
                scan.history.setdefault(company.ticker, []).append(
                    {"date": event["start"], "event_type": etype,
                     "title": event["title"], "url": event["url"]})
            elif upcoming:
                scan.loose_hits.setdefault(company.ticker, []).append(
                    {"ticker": company.ticker, "title": event["title"], "url": event["url"],
                     "snippet": event["text"][:company_sources.web.SNIPPET_CAP], "score": 1.0,
                     "verified": True, "source_text": event["text"],
                     "company_links": [event["url"]]})
    return scan


def load_history(path: Path | None = None) -> dict[str, list[dict]]:
    path = path or HISTORY_PATH
    if not path.exists():
        return {}
    doc = json.loads(path.read_text(encoding="utf-8"))
    events = doc.get("events")
    return events if isinstance(events, dict) else {}


def merge_history(new: dict[str, list[dict]], path: Path | None = None) -> int:
    """Union this run's past events into the committed file. Never replaces: a feed
    that drops old years, or a company that fails this week, must not erase a record."""
    path = path or HISTORY_PATH
    merged = load_history(path)
    added = 0
    for ticker, events in new.items():
        have = {(e["date"], e["event_type"]) for e in merged.get(ticker, [])}
        for event in events:
            if (event["date"], event["event_type"]) not in have:
                merged.setdefault(ticker, []).append(event)
                have.add((event["date"], event["event_type"]))
                added += 1
    if added or not path.exists():
        for ticker in merged:
            merged[ticker].sort(key=lambda e: e["date"])
        path.parent.mkdir(parents=True, exist_ok=True)
        body = json.dumps({"schema_version": 1, "source": "company investor-site events feeds",
                           "events": dict(sorted(merged.items()))}, indent=1, ensure_ascii=False)
        tmp = path.with_name(path.name + ".tmp.new")
        tmp.write_text(body + "\n", encoding="utf-8", newline="\n")
        tmp.replace(path)
    return added
