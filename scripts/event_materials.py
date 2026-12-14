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
sys.path.insert(0, str(ROOT / "scripts"))      # transcript_quality, also when imported as scripts.event_materials

from src.discovery import company_sources  # noqa: E402
from src.outputs import ticktick as tt  # noqa: E402

COVERAGE_ROOT = Path.home() / "Dropbox" / "Companies_Stocks_Sectors_Ratings_Coverage"
FEED_MAP = ROOT / "src" / "discovery" / "ir_event_feeds.json"
WINDOW_DAYS = 21          # an event older than this is not picked up
N_TAKEAWAYS = 5
# One JSON record per processed event: what the company provided, what was filed,
# the takeaways. Committed, so it is also the history of days already processed.
MANIFEST_DIR = ROOT / "exports" / "event_materials"
# JP 2026-12-09: "why don't you just do a local processing on mac studio for all of them as
# soon as the recording is out? ... no reason to wait on it since its free to produce our own."
# So an event owes an OWN transcript from day 0 and Fiscal.ai's whenever it appears; the two
# are scored against each other the moment both are filed (scripts/transcript_quality.py).
TRANSCRIPT_OVERDUE_DAYS = 7     # no transcript of EITHER kind a week on: due every day until there is one
TRANSCRIPT_WINDOW_DAYS = 60     # stop asking about a transcript after this
KIND_LABELS = {"deck": "Deck", "press_release": "Press release", "transcript": "Transcript",
               "own_transcript": "Own transcript", "webcast": "Webcast / replay", "other": "Other"}
EXPECTED = ("deck", "press_release", "transcript", "own_transcript", "webcast")   # every event gets a line for each
REFERENCE_SOURCE = "fiscal.ai"      # the transcript our own is scored against
STATUSES = ("filed", "link", "not_posted", "none")
WORK_WAITING = 10         # exit code scripts/check_interactive_jobs.py reads as "due"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
      # Lilly's event site answers 403 to anything short of a browser's full header set.
      "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/pdf,*/*;q=0.8",
      "Accept-Language": "en-US,en;q=0.9", "Upgrade-Insecure-Requests": "1",
      "sec-ch-ua": '"Chromium";v="131", "Not_A Brand";v="24"', "sec-ch-ua-mobile": "?0",
      "sec-ch-ua-platform": '"Windows"', "Sec-Fetch-Dest": "document",
      "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Site": "none"}
# A Coverage Manager ticker can hold a space ("GN DC"); `[^|\s]+` skipped those tasks.
_KEY = re.compile(re.escape(tt.KEY_MARKER) + r"([^|\n]+?)\|([^|\s]+)\|(\d{4}-\d\d-\d\d)\|(\d{4}-\d\d-\d\d)?")
_DOCS = re.compile(r"^company\s*docs?$", re.I)


def parse_task(task: dict) -> dict | None:
    """The event a task stands for, or None for a task this system did not write."""
    content = task.get("content") or ""
    m = _KEY.search(content.replace("\\_", "_"))   # a hand edit can escape the underscore
    if not m:
        return _parse_legacy(task)
    ticker, event_type, start, end = m.groups()
    top = content.find(tt.BODY_ANCHOR)
    company = re.search(r"^- Company: (.+)$", content, re.M)
    return {"ticker": ticker, "event_type": event_type, "start": start, "end": end or start,
            "company": company.group(1).strip() if company else ticker,
            "has_takeaways": top > 0 and content[:top].lstrip().startswith(tt.TAKEAWAYS_HEADER),
            "task": task}


_LEGACY_TITLE = re.compile(r"^\[(Investor Day|Analyst Day|R&D Day|Capital Markets Day)\] ([A-Z0-9.\- ]+)$")
_LEGACY_TYPES = {"Investor Day": "investor_day", "Analyst Day": "analyst_day", "R&D Day": "rd_day",
                 "Capital Markets Day": "capital_markets_day"}
_LEGACY_BODY = re.compile(r"^[^\n]+\nConfidence: ", re.M)    # "Affirm Holdings Inc\nConfidence: 0.92"


def _parse_legacy(task: dict) -> dict | None:
    """A task this system wrote before 2026-10-04: `[Investor Day] AFRM`, no key line,
    body `<Company>\\nConfidence: ...`. Still an event JP may want processed."""
    title = _LEGACY_TITLE.match((task.get("title") or "").strip())
    content = task.get("content") or ""
    body = _LEGACY_BODY.search(content)
    day = (task.get("dueDate") or "")[:10]
    if not title or not body or not re.fullmatch(r"\d{4}-\d\d-\d\d", day):
        return _parse_hand(task)
    return {"ticker": title.group(2).strip(), "event_type": _LEGACY_TYPES[title.group(1)],
            "start": day, "end": day, "company": content[body.start():].split("\n", 1)[0].strip(),
            "has_takeaways": content.lstrip().startswith(tt.TAKEAWAYS_HEADER), "task": task}


HAND_TASKS = MANIFEST_DIR / "_hand_tasks.json"


def _parse_hand(task: dict, registry: Path | None = None) -> dict | None:
    """A task JP typed himself ("HUM IR Day", no description) is an event only when it is
    listed in `_hand_tasks.json` by its exact title and due day, with the event's real
    ticker, type and date (JP 2026-12-09 said yes to processing the 16 from 2025).
    Any other hand-made task stays untouched."""
    path = registry or HAND_TASKS
    if not path.exists():
        return None
    title, day = (task.get("title") or "").strip(), (task.get("dueDate") or "")[:10]
    for row in json.loads(path.read_text(encoding="utf-8"))["tasks"]:
        if row["title"] == title and row["due"] == day:
            content = task.get("content") or ""
            return {"ticker": row["ticker"], "event_type": row["event_type"], "start": row["start"],
                    "end": row.get("end") or row["start"], "company": row["company"], "hand": True,
                    "has_takeaways": content.lstrip().startswith(tt.TAKEAWAYS_HEADER), "task": task}
    return None


def manifest_path(ticker: str, start: str, root: Path | None = None) -> Path:
    return (root or MANIFEST_DIR) / f"{ticker.upper()}_{start}.json"


def load_manifest(ev: dict, root: Path | None = None) -> dict:
    path = manifest_path(ev["ticker"], ev["start"], root)
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"schema_version": 1, "ticker": ev["ticker"], "company": ev["company"],
            "event_type": ev["event_type"], "start": ev["start"], "end": ev["end"],
            "materials": [], "takeaways": [], "takeaways_read": None}


def save_manifest(m: dict, root: Path | None = None) -> Path:
    path = manifest_path(m["ticker"], m["start"], root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(m, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def record(m: dict, kind: str, status: str, on: date, title: str = "", url: str = "",
           file: str = "", source: str = "", detail: str = "") -> None:
    """Add or replace one material. A kind's 'not posted' / 'none' line is dropped
    the moment a real item of that kind arrives, and replaced by a newer check."""
    if kind not in KIND_LABELS or status not in STATUSES:
        raise SystemExit(f"unknown kind/status: {kind}/{status}")
    item = {"kind": kind, "status": status, "title": title, "url": url, "file": file,
            "source": source, "detail": detail, "checked": on.isoformat()}
    absent = ("not_posted", "none")
    same = lambda o: o["kind"] == kind and (
        o["status"] in absent or status in absent or (o["file"], o["url"]) == (file, url))
    if status in absent and any(o["kind"] == kind and o["status"] not in absent for o in m["materials"]):
        return                                  # we hold the real thing; never downgrade it
    m["materials"] = [o for o in m["materials"] if not same(o)] + [item]


def guess_kind(title: str, name: str) -> str:
    text = f"{title} {name}".lower()
    if "transcript" in text:
        return "transcript"
    if "press" in text or "release" in text or "news" in text:
        return "press_release"
    if "webcast" in text or "replay" in text:
        return "webcast"
    return "deck" if name.lower().endswith((".pdf", ".pptx")) else "other"


def has_transcript(m: dict) -> bool:
    return any(o["kind"] == "transcript" and o["status"] == "filed" for o in m["materials"])


def transcript_closed(m: dict) -> bool:
    """Filed, or explicitly recorded as never coming (`mark --status none`)."""
    return any(o["kind"] == "transcript" and o["status"] in ("filed", "none") for o in m["materials"])


def own_closed(m: dict) -> bool:
    """Our own transcript is filed, or ruled out (`mark --kind own_transcript --status none`:
    no recording exists)."""
    return any(o["kind"] == "own_transcript" and o["status"] in ("filed", "none") for o in m["materials"])


def days_since(m_or_ev: dict, today: date) -> int:
    return (today - date.fromisoformat(m_or_ev["end"])).days


def pending(tasks: list[dict], today: date, root: Path | None = None) -> list[dict]:
    """Held events that still owe something, each with a `reason`:
    no takeaways yet (within WINDOW_DAYS), or takeaways written but no transcript
    filed (within TRANSCRIPT_WINDOW_DAYS; `overdue` from TRANSCRIPT_OVERDUE_DAYS)."""
    out = []
    for task in tasks:
        ev = parse_task(task)
        if ev is None:
            continue
        age = days_since(ev, today)
        if age < 0:
            continue
        m = load_manifest(ev, root)
        if not ev["has_takeaways"]:
            if age <= WINDOW_DAYS:
                out.append(dict(ev, reason="no takeaways yet", overdue=False, checked_today=False))
        elif age <= TRANSCRIPT_WINDOW_DAYS:
            # Anything recorded "not posted yet" keeps the event open (J&J's slides),
            # and so does a transcript nobody has recorded at all.
            waiting = [o for o in m["materials"] if o["status"] == "not_posted"]
            no_transcript, no_own = not transcript_closed(m), not own_closed(m)
            no_site = age <= WINDOW_DAYS and not m.get("site_check")
            if not waiting and not no_transcript and not no_own:
                if no_site:
                    out.append(dict(ev, overdue=False, checked_today=False, reason=SITE_REASON))
                continue
            checks = [o["checked"] for o in waiting]
            for kind, missing in (("transcript", no_transcript), ("own_transcript", no_own)):
                if missing and not any(o["kind"] == kind for o in waiting):
                    checks.append("")                   # never looked for
            overdue = no_transcript and no_own and age >= TRANSCRIPT_OVERDUE_DAYS
            owed = sorted({KIND_LABELS[o["kind"]].lower() for o in waiting if o["kind"] != "own_transcript"}
                          | ({"transcript"} if no_transcript else set()))
            parts = (["own transcript not made yet"] if no_own else []) + (
                [f"{' and '.join(owed)} not posted yet"] if owed else []) + ([SITE_REASON] if no_site else [])
            out.append(dict(ev, overdue=overdue,
                            checked_today=not no_site and min(checks) == today.isoformat(), reason=(
                f"no transcript of any kind {age} days after the event - make our own from the audio" if overdue
                else f"{'; '.join(parts)} ({age} days after the event)")))
    return sorted(out, key=lambda e: (e["start"], e["ticker"]))


# JP 2026-12-11: "You need to look at ROIV website. you should always check the website to
# see if they have more documents than what is on fiscal.ai." (IDEXX's and Align's 2025
# decks were only on the company sites.) An event stays on the list until the check is
# RECORDED with what was found, so the rule cannot be skipped by forgetting it.
SITE_REASON = "company website not checked for more documents"


def record_site_check(m: dict, on: date, url: str, found: str) -> None:
    if not url.lower().startswith(("http://", "https://")) or not found.strip():
        raise SystemExit("a site check needs the page that was read (--url) and what was found (--found)")
    m["site_check"] = {"checked": on.isoformat(), "url": url, "found": found.strip()}


def site_line(m: dict) -> list[str]:
    c = m.get("site_check")
    return [f"- Company website: checked {c['checked']}, {c['found']} ([page]({c['url']}))"] if c else []


def work_waiting(rows: list[dict]) -> bool:
    """Something to do TODAY: takeaways owed, an own transcript not made or a posted one
    not yet looked for today, or no transcript of either kind after a week."""
    return any(not r["checked_today"] or r["overdue"] for r in rows)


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
    manifest, today = load_manifest(ev), date.today()
    for m in items:
        if m.get("link_only"):
            print(f"{m['title']}: {m['url']}")
            title = m["title"].replace(" (link only, not downloaded)", "")
            record(manifest, guess_kind(title, "") if "webcast" in title.lower() else "other",
                   "link", today, title=title, url=m["url"], source="company calendar")
    if not files:
        save_manifest(manifest)
        print(f"No files on the company's calendar entry for {ev['ticker']} {ev['start']}. "
              "Find the deck / release by hand and pass each with --url.")
        return 1
    docs = company_docs_folder(ev["ticker"], ev["company"])
    work = Path(tempfile.mkdtemp(prefix=f"materials_{ev['ticker']}_"))
    for m in files:
        name = (_BAD_CHARS.sub("_", m["name"]) if m.get("name")
                else filed_name(m["url"], ev["ticker"], ev["start"], m.get("event", "")))
        got = download(m["url"], work, name)
        print(file_into(docs, got))
        record(manifest, m.get("kind") or guess_kind(m.get("title", ""), got.name), "filed", today,
               title=m.get("title", ""), url=m["url"], file=got.name, source="company")
        if got.suffix.lower() == ".pdf":
            text = work / (got.stem + ".txt")
            print(f"text for reading: {text}  ({pdf_text(got, text)} pages)")
    save_manifest(manifest)
    refresh(ev, manifest)
    return 0


def quality_line(row: dict) -> str:
    pct = lambda v: f"{v * 100:.1f}%"
    out = f"word accuracy {pct(row['word_accuracy'])}, numbers found {pct(row['numbers_found'])}"
    if row.get("speaker_accuracy") is not None:
        out += f", speakers right {pct(row['speaker_accuracy'])}"
    return out


def score_transcripts(m: dict, docs: Path, today: date, log: Path | None = None) -> dict | None:
    """Once our own transcript and Fiscal.ai's are both filed, score ours against it,
    append the row to the quality log and show the result on the task. Scored again
    only when either file or how ours was made has changed."""
    import transcript_quality as tq
    filed = lambda kind: [o for o in m["materials"] if o["kind"] == kind and o["status"] == "filed"]
    own = filed("own_transcript")
    ref = [o for o in filed("transcript") if REFERENCE_SOURCE in o["source"].lower()]
    if not own or not ref:
        return None
    own_path, ref_path = docs / own[-1]["file"], docs / ref[-1]["file"]
    if not own_path.is_file() or not ref_path.is_file() or ref_path.suffix.lower() != ".txt":
        return None
    try:
        row = tq.score_files(own_path, ref_path, m["ticker"], m["start"], today=today)
    except SystemExit as exc:          # a reference we cannot read must not undo the filing
        print(f"not scored: {exc}", file=sys.stderr)
        return None
    same = lambda r: {k: r.get(k) for k in row if k != "scored"}
    if same(m.get("transcript_quality") or {}) == same(row):
        own[-1]["detail"] = f"against Fiscal.ai's: {quality_line(m['transcript_quality'])}"
        return None
    tq.append_log(row, log)
    m["transcript_quality"] = row
    own[-1]["detail"] = f"against Fiscal.ai's: {quality_line(row)}"
    return row


def company_transcript(m: dict) -> dict | None:
    """The transcript the company itself posted for the day, when one is filed (a PDF, kind `other`)."""
    got = [o for o in m["materials"] if o["kind"] == "other" and o["status"] == "filed"
           and o["file"].lower().endswith(".pdf") and "transcript" in (o["file"] + " " + o["title"]).lower()]
    return got[-1] if got else None


def score_company(m: dict, docs: Path, today: date, log: Path | None = None) -> dict | None:
    """JP 2026-12-14: keep Fiscal.ai as the reference, add the company's own transcript as a
    second score, and "see if fiscal.ai and the company provided one are different". So ours
    AND Fiscal.ai's are each scored against the company's; both lines of the task say so."""
    import transcript_quality as tq
    co = company_transcript(m)
    filed = lambda kind: [o for o in m["materials"] if o["kind"] == kind and o["status"] == "filed"
                          and o["file"].lower().endswith(".txt")]
    own = filed("own_transcript")
    fis = [o for o in filed("transcript") if REFERENCE_SOURCE in o["source"].lower()]
    if not co or not (own or fis) or not (docs / co["file"]).is_file():
        return None
    path = lambda got: docs / got[-1]["file"] if got and (docs / got[-1]["file"]).is_file() else None
    try:
        rows = tq.company_rows(m["ticker"], m["start"], docs / co["file"], path(own), path(fis), today)
    except SystemExit as exc:
        print(f"not scored against the company's transcript: {exc}", file=sys.stderr)
        return None
    same = lambda r: {k: v for k, v in (r or {}).items() if k != "scored"}
    before = m.get("transcript_quality_company") or {}
    for key, row in rows.items():
        if same(before.get(key)) != same(row):
            tq.append_log(row, log)
    m["transcript_quality_company"] = {k: rows[k] if same(before.get(k)) != same(rows[k]) else before[k] for k in rows}
    for key, got in (("own", own), ("fiscal", fis)):
        row = m["transcript_quality_company"].get(key)
        if not row or not got:
            continue
        note = f"against the company's own transcript: {quality_line(row)}"
        if key == "fiscal" and row.get("longest_missing_stretch", 0) >= 500:
            note += (f"; {row['longest_missing_stretch']:,} words in a row of the company's transcript "
                     "are not in this recording")
        base = got[-1]["detail"].split("; against the company's own transcript:")[0]
        got[-1]["detail"] = note if key == "fiscal" else (f"{base}; {note}" if base else note)
    return m["transcript_quality_company"]


def cmd_company_scores(args) -> int:
    """Score every event that has a company-posted transcript, and refresh its task."""
    for path in sorted(MANIFEST_DIR.glob("*_20*.json")):
        m = json.loads(path.read_text(encoding="utf-8"))
        if not company_transcript(m) or not m.get("folder"):
            continue
        got = score_company(m, Path.home() / m["folder"], date.today())
        if not got:
            continue
        save_manifest(m)
        print(f"{m['ticker']} {m['start']}: " + "; ".join(f"{k} {quality_line(r)}" for k, r in got.items()))
        try:
            refresh(_find(m["ticker"], m["start"]), m)
        except SystemExit as exc:
            print(f"  task not refreshed: {exc}", file=sys.stderr)
    return 0


def file_into(docs: Path, got: Path, replace: bool = False) -> str:
    """Copy into Company Docs; never overwrite a different file of the same name
    (`replace` is for a file we made ourselves)."""
    dest = docs / got.name
    if dest.exists() and dest.stat().st_size == got.stat().st_size and not replace:
        return f"already filed: {dest}"
    if dest.exists() and not replace:
        raise SystemExit(f"a different file is already at {dest}; not overwritten")
    shutil.copy2(got, dest)
    return f"filed: {dest}  ({got.stat().st_size / 1e6:.1f} MB)"


def cmd_add(args) -> int:
    """A file already on this PC (a transcript saved from Fiscal.ai, one we made)."""
    ev = _find(args.ticker, args.date)
    src = Path(args.file)
    if not src.is_file() or not src.stat().st_size:
        raise SystemExit(f"no such file, or empty: {src}")
    work = Path(tempfile.mkdtemp(prefix=f"materials_{ev['ticker']}_"))
    got = work / _BAD_CHARS.sub("_", args.name or src.name)
    shutil.copy2(src, got)
    docs = company_docs_folder(ev["ticker"], ev["company"])
    # Our own transcript is rewritten when its speakers are named or a better model is run;
    # nothing a company or vendor provided is ever overwritten.
    print(file_into(docs, got, replace=args.kind == "own_transcript"))
    manifest = load_manifest(ev)
    record(manifest, args.kind, "filed", date.today(), title=args.title, url=args.url,
           file=got.name, source=args.source)
    row = score_transcripts(manifest, docs, date.today())
    if row:
        print(f"scored against Fiscal.ai: {quality_line(row)}")
    for key, r in (score_company(manifest, docs, date.today()) or {}).items():
        print(f"against the company's own transcript, {key}: {quality_line(r)}")
    save_manifest(manifest)
    refresh(ev, manifest)
    return 0


def cmd_mark(args) -> int:
    """Record a link, or that something is not posted yet / was never provided."""
    ev = _find(args.ticker, args.date)
    manifest = load_manifest(ev)
    record(manifest, args.kind, args.status, date.today(), title=args.title, url=args.url,
           source=args.source, detail=args.detail)
    save_manifest(manifest)
    refresh(ev, manifest)
    return 0


def cmd_site(args) -> int:
    """Record that the company's own investor site was read for this event."""
    ev = _find(args.ticker, args.date)
    manifest = load_manifest(ev)
    record_site_check(manifest, date.today(), args.url, args.found)
    save_manifest(manifest)
    refresh(ev, manifest)
    return 0


def clean_takeaways(lines: list[str]) -> list[str]:
    bullets = [ln.strip().lstrip("-*• ").strip() for ln in lines if ln.strip()]
    if len(bullets) != N_TAKEAWAYS:
        raise SystemExit(f"need exactly {N_TAKEAWAYS} takeaways, got {len(bullets)}")
    return bullets


def material_lines(m: dict, today: date) -> list[str]:
    """One line per thing the company provided, and one for each EXPECTED kind even
    when there is nothing: a missing transcript is stated, never left out."""
    age, out = days_since(m, today), []
    for kind in list(EXPECTED) + ["other"]:
        label = KIND_LABELS[kind]
        items = [o for o in m["materials"] if o["kind"] == kind]
        if not items and kind == "other":
            continue
        if not items:
            items = [{"status": "not_posted" if kind in ("transcript", "own_transcript") else "none", "checked": "",
                      "title": "", "url": "", "file": "", "source": "", "detail": ""}]
        for o in items:
            via = f" ({o['source']})" if o["source"] and o["source"] != "company" else ""
            extra = f" - {o['detail']}" if o["detail"] else ""
            when = f"checked {o['checked']}" if o["checked"] else "not checked"
            name = o["title"] or label
            if o["status"] == "filed":
                out.append(f"- {label}: filed - {o['file']}{via}{extra}")
            elif o["status"] == "link":
                out.append(f"- {label}: [{name}]({o['url']}){extra}")
            elif o["status"] == "none":
                out.append(f"- {label}: none provided ({when}){extra}")
            elif kind == "own_transcript":
                out.append(f"- {label}: not made yet ({when}){extra}")
            elif kind == "transcript" and age >= TRANSCRIPT_OVERDUE_DAYS and not own_closed(m):
                out.append(f"- {label}: NONE posted {age} days after the event ({when}) - "
                           f"to be made from the webcast audio{extra}")
            else:
                out.append(f"- {label}: not posted yet ({when}, {age} days after the event){extra}")
    return out


# --- Stock reaction and where the files are (JP 2026-12-09) --------------------------
# "In the post-event update I want you to include the stock reaction to the event on
# that day. Also include where the materials are stored so I can find them."
_YAHOO_SUFFIX = {"DC": ".CO", "SS": ".ST", "LN": ".L", "FP": ".PA", "GY": ".DE", "DE": ".DE",
                 "IM": ".MI", "CH": ".SW", "AU": ".AX", "JP": ".T"}
_LOCAL_INDEX = {".AX": ("^AXJO", "ASX 200"), ".CO": ("^OMXC25", "OMX Copenhagen 25"),
                ".ST": ("^OMX", "OMX Stockholm 30"), ".L": ("^FTSE", "FTSE 100"),
                ".PA": ("^FCHI", "CAC 40"), ".DE": ("^GDAXI", "DAX"), ".SW": ("^SSMI", "SMI"),
                ".T": ("^N225", "Nikkei 225"), ".MI": ("FTSEMIB.MI", "FTSE MIB")}
US_BENCH = ("^GSPC", "S&P 500")
HEALTHCARE_BENCH = ("XLV", "healthcare (XLV)")


def yahoo_symbol(ticker: str) -> str:
    """Coverage Manager writes `GN DC` / `COH.AX`; the price source wants `GN.CO` / `COH.AX`."""
    parts = ticker.strip().split()
    if len(parts) == 2 and parts[1].upper() in _YAHOO_SUFFIX:
        return parts[0].replace("-", "") + _YAHOO_SUFFIX[parts[1].upper()]
    return ticker.strip()


def benchmarks(symbol: str, healthcare: bool) -> list[tuple[str, str]]:
    for suffix, bench in _LOCAL_INDEX.items():
        if symbol.upper().endswith(suffix.upper()):
            return [bench]
    return [US_BENCH] + ([HEALTHCARE_BENCH] if healthcare else [])


def _closes(symbol: str, start: date, end: date) -> list[tuple[str, float]]:
    """Unadjusted daily closes, oldest first. The only network call in this section."""
    import yfinance as yf
    frame = yf.Ticker(symbol).history(start=start.isoformat(), end=end.isoformat(),
                                      auto_adjust=False)
    return [(ix.date().isoformat(), float(row["Close"])) for ix, row in frame.iterrows()
            if row["Close"] == row["Close"]]


def _move(closes: list[tuple[str, float]], start: str, end: str) -> dict | None:
    """Close before the event's first day -> close on its last day, and the next
    trading day after that. None while the last day's close does not exist yet."""
    before = [c for c in closes if c[0] < start]
    during = [c for c in closes if start <= c[0] <= end]
    after = [c for c in closes if c[0] > end]
    if not before or not during or during[-1][0] != end:
        return None
    prev, last = before[-1], during[-1]
    out = {"prev_day": prev[0], "prev_close": round(prev[1], 4), "day": last[0],
           "close": round(last[1], 4), "pct": round((last[1] / prev[1] - 1) * 100, 2)}
    if after:
        out["next_day"] = after[0][0]
        out["next_pct"] = round((after[0][1] / last[1] - 1) * 100, 2)
    return out


# JP 2026-12-11: "include the relevant broad index that day as well as 1 key comp, if easy
# to know. So for DGX I would want to know how LH did that day. For HUM ... UNH. for CAH
# ... MCK or COR". The closest listed peers are a judgement, so they are a hand-kept file
# (price-source symbols, at most two per company). No entry means no comp is printed.
KEY_COMPS = MANIFEST_DIR / "_key_comps.json"
MAX_COMPS = 2


def key_comps(ticker: str, path: Path | None = None) -> list[str]:
    try:
        table = json.loads((path or KEY_COMPS).read_text(encoding="utf-8"))
    except OSError:
        return []
    return [str(c) for c in table.get(ticker.upper(), [])][:MAX_COMPS]


def stock_reaction(ticker: str, start: str, end: str, healthcare: bool, today: date,
                   closes=_closes, comps: tuple | list = ()) -> dict:
    symbol = yahoo_symbol(ticker)
    lo, hi = date.fromisoformat(start) - timedelta(days=10), date.fromisoformat(end) + timedelta(days=8)
    # A bar dated today is the LAST TRADE while the market is open, not a close
    # (2026-12-09: Roivant's "close" was printed at midday). Only finished days count.
    done = lambda sym: [c for c in closes(sym, lo, hi) if c[0] < today.isoformat()]
    out = {"symbol": symbol, "checked": today.isoformat(), "source": "Yahoo Finance daily closes",
           "stock": _move(done(symbol), start, end), "benchmarks": []}
    for bench, label in benchmarks(symbol, healthcare):
        out["benchmarks"].append({"symbol": bench, "label": label, "move": _move(done(bench), start, end)})
    out["comps"] = []
    for comp in comps:
        try:
            move = _move(done(comp), start, end)
        except Exception:                        # a comp with no price history is said, not fatal
            move = None
        out["comps"].append({"symbol": comp, "move": move})
    return out


# Coverage Manager lists Ypsomed as plain `YPSN` on exchange code EBS; the price source
# wants `YPSN.SW`. Without this the 2025 Capital Markets Day had "no closing price".
_EXCHANGE_SUFFIX = {"EBS": ".SW", "GER": ".DE", "PAR": ".PA", "LSE": ".L", "CPH": ".CO", "STO": ".ST",
                    "MIL": ".MI", "JPX": ".T", "ASX": ".AX", "AMS": ".AS", "HKG": ".HK"}


def _universe_row(ticker: str) -> dict:
    import csv
    path = Path(os.environ.get("COVERAGE_MANAGER_PATH", str(ROOT.parent / "Coverage Manager"))) / "exports" / "universe.csv"
    try:
        with path.open(encoding="utf-8-sig", newline="") as fh:
            for row in csv.DictReader(fh):
                if row.get("Ticker", "").upper() == ticker.upper():
                    return row
    except OSError:
        pass
    return {}


def _is_healthcare(ticker: str) -> bool:
    return _universe_row(ticker).get("YF Sector", "") == "Healthcare"


def price_ticker(ticker: str, row: dict) -> str:
    """The ticker with its exchange suffix when Coverage Manager holds it bare."""
    suffix = _EXCHANGE_SUFFIX.get((row.get("Exchange Code") or "").upper(), "")
    bare = "." not in ticker and " " not in ticker.strip()
    return ticker + suffix if suffix and bare else ticker


def reaction_lines(m: dict) -> list[str]:
    """Always printed, so a missing price is stated instead of the line vanishing."""
    r = m.get("reaction")
    if not r:
        return ["- not looked up yet"]
    s = r.get("stock")
    if not s:
        return [f"- no closing price for {r['symbol']} on {m['end']} yet (checked {r['checked']})"]
    def pct(v): return f"{v:+.1f}%"
    def versus(key):
        got = "".join(f"; {b['label']} {pct(b['move'][key])}" for b in r["benchmarks"]
                      if b.get("move") and key in b["move"])
        peers = [f"{c['symbol']} {pct(c['move'][key])}" if c.get("move") and key in c["move"]
                 else (f"{c['symbol']} no price" if key == "pct" else "") for c in r.get("comps", [])]
        peers = [x for x in peers if x]
        return got + (f"; key comp{'s' if len(peers) > 1 else ''} {', '.join(peers)}" if peers else "")
    span = s["day"] if m["start"] == m["end"] else f"{m['start']} to {s['day']}"
    out = [f"- {span}: {m['ticker']} {pct(s['pct'])} (close {s['close']:,.2f} from {s['prev_close']:,.2f} "
           f"on {s['prev_day']}){versus('pct')}"]
    if "next_pct" in s:
        out.append(f"- Next trading day {s['next_day']}: {m['ticker']} {pct(s['next_pct'])}{versus('next_pct')}")
    return out


def ensure_reaction(m: dict, today: date, closes=_closes) -> bool:
    """Look the move up once the event has ended, and again until the next trading
    day's close is in. True when the record changed."""
    r = m.get("reaction") or {}
    if date.fromisoformat(m["end"]) > today:
        return False
    comps = key_comps(m["ticker"])
    # a comp added to the file later is looked up for an event already complete
    comps_current = [c["symbol"] for c in r.get("comps", [])] == comps
    if comps_current and ((r.get("stock") or {}).get("next_pct") is not None
                          or r.get("checked") == today.isoformat()):
        return False
    try:
        row = _universe_row(m["ticker"])
        m["reaction"] = stock_reaction(price_ticker(m["ticker"], row), m["start"], m["end"],
                                       row.get("YF Sector", "") == "Healthcare", today, closes, comps)
    except Exception as exc:                     # a price outage must not block the takeaways
        print(f"stock reaction not available for {m['ticker']}: {exc}", file=sys.stderr)
        return False
    return True


def stored_in(m: dict) -> str | None:
    """The folder the filed materials sit in, as JP would type it in Explorer.
    Reads the disk, so `refresh` calls it and the renderer only prints `m["folder"]`."""
    if not any(o["status"] == "filed" for o in m["materials"]):
        return None
    try:
        docs = company_docs_folder(m["ticker"], m["company"])
    except SystemExit:
        return None
    try:
        return "Dropbox\\" + str(docs.relative_to(Path.home() / "Dropbox"))
    except ValueError:
        return str(docs)


def render_block(m: dict, today: date) -> str:
    """What sits above the generated `- Company:` block: takeaways, then materials."""
    if len(m["takeaways"]) != N_TAKEAWAYS:
        raise SystemExit(f"need exactly {N_TAKEAWAYS} takeaways, got {len(m['takeaways'])}")
    body = [f"{tt.TAKEAWAYS_HEADER} (materials read {m['takeaways_read']})"]
    body += [f"- {b}" for b in m["takeaways"]]
    body += ["", "Stock reaction (close to close)"] + reaction_lines(m)
    body += ["", "Materials from the day"]
    if m.get("folder"):
        body.append(f"- Stored in: {m['folder']}")
    body += material_lines(m, today) + site_line(m)
    return "\n".join(body) + "\n\n"


HAND_NOTE = "JP's own note:"


def with_takeaways(content: str, block: str, hand: bool = False) -> str:
    top = content.find(tt.BODY_ANCHOR)
    if top < 0 and hand:
        # a task JP typed: our block first, and whatever he wrote kept beneath a marker
        if HAND_NOTE in content:
            return block + content[content.find(HAND_NOTE):]
        return block + (f"{HAND_NOTE}\n{content}" if content.strip() else "")
    if top < 0:
        legacy = _LEGACY_BODY.search(content)
        if not legacy:
            raise SystemExit("task has no '- Company:' line; let the weekly job reformat it first")
        top = legacy.start()
    return block + content[top:]


def refresh(ev: dict, manifest: dict) -> bool:
    """Rewrite the task's top block from the manifest. Nothing is written before
    the takeaways exist: materials alone never mark an event as processed."""
    if not manifest["takeaways"]:
        return False
    changed = ensure_reaction(manifest, date.today())
    where = stored_in(manifest)
    if where and manifest.get("folder") != where:
        manifest["folder"], changed = where, True
    if changed:
        save_manifest(manifest)
    task = dict(ev["task"])
    task["content"] = with_takeaways(task.get("content") or "", render_block(manifest, date.today()),
                                     hand=bool(ev.get("hand")))
    if task["content"] == ev["task"].get("content"):
        return False
    resp = requests.post(f"{tt.API_BASE}/task/{task['id']}", headers=tt._headers(), json=task, timeout=15)
    tt._check(resp, f"update task {task['id']}")
    print(f"TickTick updated: {task['title']}")
    return True


def cmd_takeaways(args) -> int:
    ev = _find(args.ticker, args.date)
    manifest = load_manifest(ev)
    manifest["takeaways"] = clean_takeaways(Path(args.file).read_text(encoding="utf-8").splitlines())
    manifest["takeaways_read"] = date.today().isoformat()
    save_manifest(manifest)
    refresh(ev, manifest)
    return 0


def cmd_refresh(args) -> int:
    ev = _find(args.ticker, args.date)
    refresh(ev, load_manifest(ev))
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
    r = sub.add_parser("refresh")
    r.add_argument("ticker"); r.add_argument("date")
    for name in ("add", "mark"):
        a = sub.add_parser(name)
        a.add_argument("ticker"); a.add_argument("date")
        a.add_argument("--kind", required=True, choices=sorted(KIND_LABELS))
        a.add_argument("--title", default=""); a.add_argument("--url", default="")
        a.add_argument("--source", default="", help='where it came from, e.g. "Fiscal.ai (Quartr)"')
        if name == "add":
            a.add_argument("--file", required=True); a.add_argument("--name", default="")
        else:
            a.add_argument("--status", required=True, choices=["link", "not_posted", "none"])
            a.add_argument("--detail", default="")
    sub.add_parser("company-scores", help="score ours and Fiscal.ai's against every company-posted transcript")
    w = sub.add_parser("site", help="record that the company's own investor site was read")
    w.add_argument("ticker"); w.add_argument("date")
    w.add_argument("--url", required=True, help="the company page that was read")
    w.add_argument("--found", required=True, help='e.g. "nothing beyond the files above" or what was added')
    args = ap.parse_args(argv)
    if args.cmd in ("pending", "check"):
        rows = pending(_open_tasks(), date.today())
        for ev in rows:
            print(f"{ev['start']}  {ev['ticker']:6} {ev['task']['title']}: {ev['reason']}"
                  + ("" if not ev["checked_today"] else "  [looked today]"))
        print(f"{len(rows)} held event(s) still owe takeaways, a transcript or a company-website check")
        return WORK_WAITING if (args.cmd == "check" and work_waiting(rows)) else 0
    return {"fetch": cmd_fetch, "takeaways": cmd_takeaways, "refresh": cmd_refresh,
            "add": cmd_add, "mark": cmd_mark, "site": cmd_site,
            "company-scores": cmd_company_scores}[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main())
