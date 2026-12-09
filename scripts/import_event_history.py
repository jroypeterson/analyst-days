"""Bring older investor / analyst / R&D / capital-markets days into "Last held".

    python scripts/import_event_history.py [--from PATH] [--dry-run]

JP 2026-12-09: "figure out and print when the last one is held. Saying you just have
2 years is not sufficient. Figure it out. get more history if needed."

The sibling project `company_events` keeps every dated event Fiscal.ai lists for each
scan-set company (back to 2005 for the oldest names). Its `exports/marquee_days.json`
is unioned into `exports/company_event_history.json` (never replaced), which
`ticktick.prior_events` already reads. `exports/company_event_coverage.json` records how
far back each company's list goes, so "none" can say how far back it looked.
This repo's GitHub job cannot see the sibling folder, so the result is committed here.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.discovery import ir_feeds  # noqa: E402

SIBLING = ROOT.parent / "company_events"
COVERAGE_PATH = ROOT / "exports" / "company_event_coverage.json"
TYPES = ("investor_day", "analyst_day", "rd_day", "capital_markets_day")


def marquee_rows(doc: dict) -> dict[str, list[dict]]:
    out = {}
    for ticker, rows in doc.get("events", {}).items():
        keep = [{"date": r["date"], "event_type": r["event_type"], "title": r.get("title", ""),
                 "url": r.get("url", ""), "source": r.get("source", "company_events")}
                for r in rows if r.get("event_type") in TYPES and r.get("date")]
        if keep:
            out[ticker] = keep
    return out


def coverage(companies_dir: Path) -> dict[str, dict]:
    out = {}
    for f in sorted(companies_dir.glob("*.json")):
        doc = json.loads(f.read_text(encoding="utf-8"))
        events = [e for e in doc.get("events", []) if e.get("kind") != "earnings"]
        if events:
            out[doc["ticker"]] = {"since": min(e["date"] for e in events), "events": len(events)}
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--from", dest="src", default=str(SIBLING))
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    src = Path(args.src)
    export = src / "exports" / "marquee_days.json"
    if not export.exists():
        raise SystemExit(f"not found: {export} (run `python ce.py export` in company_events)")
    new = marquee_rows(json.loads(export.read_text(encoding="utf-8")))
    cov = coverage(src / "data" / "companies")
    print(f"{sum(map(len, new.values()))} marquee days for {len(new)} companies; event lists for {len(cov)} companies")
    if args.dry_run:
        return 0
    print(f"added to history: {ir_feeds.merge_history(new)}")
    COVERAGE_PATH.write_text(json.dumps({"schema_version": 1, "source": "company_events (Fiscal.ai event lists)",
                                         "coverage": cov}, indent=1) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
