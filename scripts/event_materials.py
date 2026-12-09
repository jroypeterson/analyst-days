"""After an analyst day has happened: fetch its materials, file them, write takeaways.

JP 2026-12-08: "After the day happens I want you to process the materials as well
and also download them to the company specific folder. In the TickTick put in the
description 5 takeaways focused on updates to long-term financial targets, growth
algorithm, any strategic changes or updates or reiteration of what the strategy is."

Runs on JP's laptop inside a Claude session (interactive job `analyst-day-materials`),
never in GitHub Actions: the company folders are in Dropbox, and Claude reads the
materials and writes the takeaways. This script does the mechanical parts.

    python scripts/event_materials.py pending            # events held, takeaways not written
    python scripts/event_materials.py check              # exit 10 = work waiting, 0 = none
    python scripts/event_materials.py fetch AVTR 2026-12-08 [--url URL ...]
    python scripts/event_materials.py takeaways AVTR 2026-12-08 --file five_lines.txt

`pending` reads the OPEN tasks of the TickTick "Analyst Days" list. A task JP has
already ticked off is invisible to TickTick's API, so it is not listed.
`fetch` finds the files attached to the event on the company's own Q4 events
calendar (100 of 369 names, `src/discovery/ir_event_feeds.json`); for any other
company pass the files with --url. Files land in `<Ticker>_<Name>/Company Docs/`
under their downloaded names (downloads_mover/CONVENTIONS.md section 4b).
`takeaways` puts exactly five bullets FIRST in the task description; the weekly job
keeps anything above its own `- Company:` line (`ticktick.write_task`).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import unquote, urlencode, urlsplit

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.discovery import company_sources  # noqa: E402
from src.outputs import ticktick as tt  # noqa: E402

COVERAGE_ROOT = Path.home() / "Dropbox" / "Companies_Stocks_Sectors_Ratings_Coverage"
FEED_MAP = ROOT / "src" / "discovery" / "ir_event_feeds.json"
WINDOW_DAYS = 21          # an event older than this is not picked up
N_TAKEAWAYS = 5
WORK_WAITING = 10         # exit code scripts/check_interactive_jobs.py reads as "due"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
      # Lilly's event site answers 403 to anything short of a browser's full header set.
      "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/pdf,*/*;q=0.8",
      "Accept-Language": "en-US,en;q=0.9", "Upgrade-Insecure-Requests": "1",
      "sec-ch-ua": '"Chromium";v="131", "Not_A Brand";v="24"', "sec-ch-ua-mobile": "?0",
      "sec-ch-ua-platform": '"Windows"', "Sec-Fetch-Dest": "document",
      "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Site": "none"}
_KEY = re.compile(re.escape(tt.KEY_MARKER) + r"([^|\s]+)\|([^|\s]+)\|(\d{4}-\d\d-\d\d)\|(\d{4}-\d\d-\d\d)?")
_DOCS = re.compile(r"^company\s*docs?$", re.I)


def parse_task(task: dict) -> dict | None:
    """The event a task stands for, or None for a task this system did not write."""
    content = task.get("content") or ""
    m = _KEY.search(content.replace("\\_", "_"))   # a hand edit can escape the underscore
    if not m:
        return None
    ticker, event_type, start, end = m.groups()
    top = content.find(tt.BODY_ANCHOR)
    company = re.search(r"^- Company: (.+)$", content, re.M)
    return {"ticker": ticker, "event_type": event_type, "start": start, "end": end or start,
            "company": company.group(1).strip() if company else ticker,
            "has_takeaways": top > 0 and content[:top].lstrip().startswith(tt.TAKEAWAYS_HEADER),
            "task": task}


def pending(tasks: list[dict], today: date) -> list[dict]:
    """Events whose last day is today or earlier (within WINDOW_DAYS), no takeaways yet."""
    out = []
    for task in tasks:
        ev = parse_task(task)
        if ev is None or ev["has_takeaways"]:
            continue
        last = date.fromisoformat(ev["end"])
        if today - timedelta(days=WINDOW_DAYS) <= last <= today:
            out.append(ev)
    return sorted(out, key=lambda e: (e["start"], e["ticker"]))


def feed_materials(ticker: str, day: str) -> list[dict]:
    """Files the company attached to its own calendar entry for that day."""
    feeds = json.loads(FEED_MAP.read_text(encoding="utf-8"))["feeds"]
    entry = feeds.get(ticker)
    if not entry:
        return []
    query = dict(company_sources.Q4_FEED_QUERY, includePresentations="true")
    base = urlsplit(entry["feed"])
    url = f"{base.scheme}://{base.netloc}/feed/Event.svc/GetEventList?" + urlencode(query)
    resp = requests.get(url, headers=UA, timeout=30)
    resp.raise_for_status()
    wanted = datetime.strptime(day, "%Y-%m-%d").strftime("%m/%d/%Y")
    out, seen = [], set()
    same_day = [i for i in resp.json()["GetEventListResult"]
                if str(i.get("StartDate", "")).startswith(wanted)]
    named = [i for i in same_day
             if company_sources.event_title_kind(i.get("Title") or "") != ("", "")]
    # J&J calls its day an "Enterprise Business Review": when no title names a marquee
    # day, take what the company put on its calendar for that date and say which entry.
    for item in named or same_day:
        print(f"calendar entry: {item.get('Title')}")
        files = [(a.get("Title") or "Document", a.get("Url"), a.get("DocumentType") == "file")
                 for a in item.get("Attachments") or []]
        files.append(("Document", item.get("DocumentPath"), True))
        for title, link, is_file in files:
            if link and link not in seen:
                seen.add(link)
                # an "online" attachment is a web page (J&J's microsite), never a file to save
                out.append({"title": title if is_file else f"{title} (link only, not downloaded)",
                            "url": link, "link_only": not is_file, "event": item.get("Title") or ""})
        webcast = (item.get("WebCastLink") or "").strip()
        if webcast:
            out.append({"title": "Webcast (link only, not downloaded)", "url": webcast, "link_only": True})
    return out


def company_docs_folder(ticker: str, company: str, root: Path = COVERAGE_ROOT) -> Path:
    """`<Ticker>_<Name>/Company Docs`, creating either level when missing."""
    if not root.exists():
        raise SystemExit(f"company folder root not found: {root}")
    t = re.escape(ticker.upper())
    pat = re.compile(rf"^(?:{t}(?:$|[_ \-.])|.*[\s\-]{t}$)", re.I)
    hits = sorted(p for p in root.iterdir() if p.is_dir() and pat.match(p.name))
    exact = [p for p in hits if p.name.upper() == ticker.upper()]
    folder = (exact or hits or [None])[0]
    if folder is None:
        folder = root / f"{ticker.upper()}_{tt.short_company_name(ticker, company)}"
        folder.mkdir()
    docs = [p for p in folder.iterdir() if p.is_dir() and _DOCS.match(p.name.strip())]
    if docs:
        return sorted(docs)[0]
    made = folder / "Company Docs"
    made.mkdir()
    return made


_SAYS_NOTHING = re.compile(r"^(press[-_ ]?release|presentation|slides|document|transcript|default|final)$", re.I)
_BAD_CHARS = re.compile(r'[<>:"/\\|?*]')


def filed_name(url: str, ticker: str, day: str, event: str) -> str:
    """The downloaded name, unless it names nothing (CONVENTIONS 4b): then
    `<TICKER> <year> <event> <what it is>.<ext>`."""
    name = _BAD_CHARS.sub("_", unquote(Path(urlsplit(url).path).name)) or "document"
    stem, ext = os.path.splitext(name)
    if _SAYS_NOTHING.match(stem):
        what = stem.replace("-", " ").replace("_", " ").lower()
        label = _BAD_CHARS.sub("", event).strip() or "analyst day"
        name = f"{ticker.upper()} {day[:4]} {label} {what}{ext}"
    return name


def download(url: str, into: Path, name: str) -> Path:
    resp = requests.get(url, headers=UA, timeout=120)
    if resp.status_code == 403 and shutil.which("curl"):
        # Measured 2026-12-08 on Lilly's site: the same headers get 403 from
        # `requests` and 200 from curl, so the block reads the connection, not the headers.
        argv = ["curl", "-sL", "--fail", "--max-time", "180"]
        origin = "{0.scheme}://{0.netloc}/".format(urlsplit(url))
        # the request that worked looked like a click from the site's own page
        like_a_click = dict(UA, **{"Referer": origin, "Sec-Fetch-Site": "same-origin",
                                   "Accept-Encoding": "identity"})
        for key, value in like_a_click.items():
            argv += ["-H", f"{key}: {value}"]
        done = subprocess.run(argv + [url], capture_output=True)
        if done.returncode:
            raise SystemExit(f"download refused (HTTP 403, and curl exit {done.returncode}): {url}")
        body = done.stdout
    else:
        resp.raise_for_status()
        body = resp.content
    if not body:
        raise SystemExit(f"empty download: {url}")
    if not os.path.splitext(name)[1] and body.startswith(b"%PDF"):
        name += ".pdf"          # `/static-files/<uuid>` carries no extension
    if name.lower().endswith(".pdf") and not body.startswith(b"%PDF"):
        raise SystemExit(f"not a PDF (the site answered with something else): {url}")
    path = into / name
    path.write_bytes(body)
    return path


def pdf_text(path: Path, out: Path) -> int:
    import fitz  # PyMuPDF; local-only dependency
    doc = fitz.open(str(path))
    with out.open("w", encoding="utf-8") as fh:
        for n, page in enumerate(doc, 1):
            fh.write(f"\n=== PAGE {n} ===\n{page.get_text()}")
    return len(doc)


def cmd_fetch(args) -> int:
    ev = _find(args.ticker, args.date)
    items = [m for m in feed_materials(ev["ticker"], ev["start"])]
    for u in args.url:          # `--url URL`, or `--url "File name=URL"` when the URL names nothing
        name, sep, link = u.partition("=http")
        items.append({"title": "Document", "url": "http" + link, "name": name.strip()} if sep
                     else {"title": "Document", "url": u})
    files = [m for m in items if not m.get("link_only")]
    for m in items:
        if m.get("link_only"):
            print(f"{m['title']}: {m['url']}")
    if not files:
        print(f"No files on the company's calendar entry for {ev['ticker']} {ev['start']}. "
              "Find the deck / release by hand and pass each with --url.")
        return 1
    docs = company_docs_folder(ev["ticker"], ev["company"])
    work = Path(tempfile.mkdtemp(prefix=f"materials_{ev['ticker']}_"))
    for m in files:
        name = (_BAD_CHARS.sub("_", m["name"]) if m.get("name")
                else filed_name(m["url"], ev["ticker"], ev["start"], m.get("event", "")))
        got = download(m["url"], work, name)
        dest = docs / got.name
        if dest.exists() and dest.stat().st_size == got.stat().st_size:
            print(f"already filed: {dest}")
        elif dest.exists():
            raise SystemExit(f"a different file is already at {dest}; not overwritten")
        else:
            shutil.copy2(got, dest)
            print(f"filed: {dest}  ({got.stat().st_size / 1e6:.1f} MB)")
        if got.suffix.lower() == ".pdf":
            text = work / (got.stem + ".txt")
            print(f"text for reading: {text}  ({pdf_text(got, text)} pages)")
    return 0


def takeaways_block(lines: list[str], on: date, filed: str) -> str:
    bullets = [ln.strip().lstrip("-*• ").strip() for ln in lines if ln.strip()]
    if len(bullets) != N_TAKEAWAYS:
        raise SystemExit(f"need exactly {N_TAKEAWAYS} takeaways, got {len(bullets)}")
    body = [f"{tt.TAKEAWAYS_HEADER} (materials read {on.isoformat()})"]
    body += [f"- {b}" for b in bullets]
    if filed:
        body.append(f"- Materials: {filed}")
    return "\n".join(body) + "\n\n"


def with_takeaways(content: str, block: str) -> str:
    top = content.find(tt.BODY_ANCHOR)
    if top < 0:
        raise SystemExit("task has no '- Company:' line; let the weekly job reformat it first")
    return block + content[top:]


def cmd_takeaways(args) -> int:
    ev = _find(args.ticker, args.date)
    lines = Path(args.file).read_text(encoding="utf-8").splitlines()
    block = takeaways_block(lines, date.today(), args.filed)
    task = dict(ev["task"])
    task["content"] = with_takeaways(task.get("content") or "", block)
    resp = requests.post(f"{tt.API_BASE}/task/{task['id']}", headers=tt._headers(), json=task, timeout=15)
    tt._check(resp, f"update task {task['id']}")
    print(f"takeaways written to: {task['title']}")
    return 0


def _open_tasks() -> list[dict]:
    return tt.list_open_tasks(tt.find_or_create_list())


def _find(ticker: str, day: str) -> dict:
    for task in _open_tasks():
        ev = parse_task(task)
        if ev and ev["ticker"] == ticker.upper() and ev["start"] == day:
            return ev
    raise SystemExit(f"no open TickTick task for {ticker.upper()} on {day}")


def main(argv=None) -> int:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
    os.environ.setdefault("COVERAGE_MANAGER_PATH", str(ROOT.parent / "Coverage Manager"))
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("pending")
    sub.add_parser("check")
    f = sub.add_parser("fetch")
    f.add_argument("ticker"); f.add_argument("date"); f.add_argument("--url", action="append", default=[])
    t = sub.add_parser("takeaways")
    t.add_argument("ticker"); t.add_argument("date"); t.add_argument("--file", required=True)
    t.add_argument("--filed", default="", help="where the files went, shown as the last bullet")
    args = ap.parse_args(argv)
    if args.cmd in ("pending", "check"):
        rows = pending(_open_tasks(), date.today())
        for ev in rows:
            print(f"{ev['start']}  {ev['ticker']:6} {ev['event_type']:22} {ev['task']['title']}")
        print(f"{len(rows)} event(s) held in the last {WINDOW_DAYS} days with no takeaways")
        return WORK_WAITING if (args.cmd == "check" and rows) else 0
    return cmd_fetch(args) if args.cmd == "fetch" else cmd_takeaways(args)


if __name__ == "__main__":
    raise SystemExit(main())
