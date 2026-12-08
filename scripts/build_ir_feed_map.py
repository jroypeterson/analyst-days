"""Find which scan-set companies publish a readable events calendar, and write the map.

    python scripts/build_ir_feed_map.py             # probe every name, rewrite the map
    python scripts/build_ir_feed_map.py --dry-run   # probe and print, write nothing

Run by hand (it makes up to six requests per company to the companies' own sites);
the weekly job only reads the result, `src/discovery/ir_event_feeds.json`. Re-run it
when the scan set changes or the weekly heartbeat names feeds that stopped answering.

A host is accepted only if it is the company's own (under the Website domain Coverage
Manager records) AND the Q4 events endpoint on it returns a list the reader can parse.
A name that was mapped before and fails today is KEPT and reported, not dropped: one
bad afternoon must not silently remove a company from the calendar scan.
"""
from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.discovery import company_sources, ir_feeds  # noqa: E402
from src.universe import load_scan_universe  # noqa: E402

PREFIXES = ("ir", "investor", "investors", "investorrelations", "www", "")


def probe(company) -> tuple[str, str | None, int, str]:
    domain = company_sources.company_domain(company)
    if not domain:
        return company.ticker, None, 0, "no website on record"
    last = "no events endpoint on any usual host"
    for prefix in PREFIXES:
        feed = f"https://{prefix + '.' if prefix else ''}{domain}"
        try:
            events = company_sources.q4_events(feed, company)
        except Exception as exc:  # each host is a guess; most do not exist
            last = f"{type(exc).__name__}: {str(exc)[:80]}"
            continue
        if events:
            return company.ticker, feed, len(events), ""
        last = "endpoint answered with no events"
    return company.ticker, None, 0, last


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args()

    universe = load_scan_universe()
    old = ir_feeds.load_feed_map()
    with ThreadPoolExecutor(args.workers) as pool:
        results = list(pool.map(probe, universe))

    feeds, lost = {}, []
    for ticker, feed, count, _why in results:
        if feed:
            feeds[ticker] = {"feed": feed, "platform": "q4", "events_seen": count,
                             "checked": date.today().isoformat()}
        elif ticker in old:
            feeds[ticker] = old[ticker]
            lost.append(ticker)
    print(f"scan set {len(universe)}: {sum(1 for r in results if r[1])} readable calendars "
          f"({len(set(feeds) - set(old))} new), {len(lost)} previously mapped did not answer")
    if lost:
        print("kept, did not answer today: " + ", ".join(sorted(lost)))
    if not args.dry_run:
        body = json.dumps({"schema_version": 1, "built": date.today().isoformat(),
                           "scan_set": len(universe), "feeds": dict(sorted(feeds.items()))},
                          indent=1)
        ir_feeds.FEED_MAP_PATH.write_text(body + "\n", encoding="utf-8", newline="\n")
        print(f"wrote {ir_feeds.FEED_MAP_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
