"""TickTick output — "Analyst Days" list.

One task per pushable event. Title format: `VEEV (Veeva) - Investor Day`.
Due date = event start_date. Description holds the full company name, dates,
ranked confirming document and other sources, rationale and stable key marker.
Company sector/REIT tags are merged with the task's existing tags.

Mirrors Slack/Calendar policy via PUSHABLE_EVENT_TYPES — conferences are
not pushed here.

Auth: TICKTICK_ACCESS_TOKEN — same token earnings_agent uses (180-day
rotation; will 401 when expired).

API:
  GET  /open/v1/project                  list projects
  POST /open/v1/project                  create project
  POST /open/v1/task                     create task
  GET  /open/v1/task/{projectId}/{id}    get task
  GET  /open/v1/project/{projectId}/data  project + its UNDONE tasks (the only listing)
  POST /open/v1/task/{id}                update task
  DELETE /open/v1/project/{pid}/task/{id}  delete task
"""
from __future__ import annotations

import logging
import csv
import os
import re
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime
from typing import Iterable, Optional
from pathlib import Path

import requests

from src.state.events_repo import is_pushable, ranked_sources

logger = logging.getLogger("analyst_days.ticktick")

API_BASE = "https://api.ticktick.com/open/v1"
LIST_NAME = "Analyst Days"
# Same parent group earnings_agent uses, so the list shows under the
# existing TickTick group in the UI.
DEFAULT_GROUP_ID = "6887b7f873800767fff51bf5"

EVENT_TYPE_LABELS = {
    "investor_day": "Investor Day",
    "analyst_day": "Analyst Day",
    "rd_day": "R&D Day",
    "capital_markets_day": "Capital Markets Day",
    "conference": "Conference",
}


class TickTickError(Exception):
    pass


class TickTickTokenExpired(TickTickError):
    pass


class TickTickNotFound(TickTickError):
    """The task id is not among the list's open tasks (completed or deleted)."""


# TickTick has no extended properties, so the natural key rides as a trailing
# content line. Same key as the Calendar extendedProperty (`gcal._event_key`):
# ticker|event_type|start|end, so a rebuilt DB can re-attach (board #456).
KEY_MARKER = "analyst-days key: "
BODY_ANCHOR = "- Company:"      # first line of the generated block (`_task_content`)
TAKEAWAYS_HEADER = "Takeaways"  # first word of the block event_materials.py writes above it


@dataclass(frozen=True)
class PushResult:
    """See gcal.PushResult; `adopted` here means an existing task matched by the
    content marker or, for tasks created before the marker existed, by exact
    title + due date within a day of start_date."""
    task_id: Optional[str]
    action: str


def event_key(event_row) -> str:
    from src.outputs.gcal import _event_key
    return _event_key(event_row)


def _token() -> str:
    t = os.environ.get("TICKTICK_ACCESS_TOKEN", "").strip()
    if not t:
        raise TickTickError("TICKTICK_ACCESS_TOKEN not set")
    return t


def _headers() -> dict:
    return {
        "Authorization": f"Bearer {_token()}",
        "Content-Type": "application/json",
    }


def _check(resp: requests.Response, where: str) -> None:
    if resp.status_code == 401:
        raise TickTickTokenExpired(f"{where}: token expired (401)")
    if resp.status_code >= 400:
        raise TickTickError(
            f"{where}: HTTP {resp.status_code} — {resp.text[:200]}"
        )


# ---------------------------------------------------------------------------
# List management
# ---------------------------------------------------------------------------


def find_or_create_list(list_name: str = LIST_NAME) -> str:
    """Return the project ID for the analyst-days list, creating it if needed."""
    resp = requests.get(f"{API_BASE}/project", headers=_headers(), timeout=15)
    _check(resp, "list projects")
    for p in resp.json():
        if p.get("name") == list_name:
            logger.info("Found TickTick list %r (id=%s)", list_name, p["id"])
            return p["id"]

    payload = {"name": list_name, "groupId": DEFAULT_GROUP_ID}
    resp = requests.post(
        f"{API_BASE}/project", headers=_headers(), json=payload, timeout=15
    )
    _check(resp, "create project")
    project = resp.json()
    pid = project.get("id")
    if not pid:
        raise TickTickError(f"create project returned no id: {project!r}")
    logger.info("Created TickTick list %r (id=%s)", list_name, pid)
    return pid


# ---------------------------------------------------------------------------
# Task content builders
# ---------------------------------------------------------------------------


_SHORT_NAMES = {"LLY": "Eli Lilly", "JNJ": "Johnson & Johnson", "BDX": "BD"}
_SUFFIX = re.compile(
    r"(?:\bAnd\s+Co|\bInc(?:orporated)?|\bCorp(?:oration)?|\bCo(?:mpany)?|\bplc|"
    r"\bLtd|\bLimited|\bSA|\bAG|\bNV|\bHoldings?|\bGroup|\bSystems|\bLaboratories)[.,\s]*$", re.I)


def short_company_name(ticker: str, name: str) -> str:
    if ticker in _SHORT_NAMES:
        return _SHORT_NAMES[ticker]
    name = (name or "").strip(" .,\t")
    while name:
        # "JPMorgan Chase & Co" -> "JPMorgan Chase", not "JPMorgan Chase &"
        shorter = re.sub(r"\s+(?:&|and)$", "", _SUFFIX.sub("", name).strip(" .,\t"), flags=re.I)
        if shorter == name:
            break
        name = shorter
    return name


def sector_tag(sector: Optional[str]) -> Optional[str]:
    return (sector or "").strip() or None


def _merge_tags(existing, *adds) -> list[str]:
    result = list(existing or [])
    have = {t.casefold() for t in result}
    for tag in adds:
        if tag and tag.casefold() not in have:
            result.append(tag)
            have.add(tag.casefold())
    return result


def load_company_tags() -> dict[str, list[str]]:
    """Fan-out reads CM once. The caller counts failures and still pushes."""
    root = os.environ.get("COVERAGE_MANAGER_PATH")
    if not root:
        raise ValueError("COVERAGE_MANAGER_PATH not set")
    with (Path(root) / "exports" / "universe.csv").open(encoding="utf-8-sig", newline="") as f:
        rows = csv.DictReader(f)
        required = {"Ticker", "Sector (JP)", "Subsector (JP)"}
        if not required <= set(rows.fieldnames or []):
            raise ValueError("universe.csv missing ticker/sector/subsector columns")
        return {r["Ticker"].strip(): _merge_tags([], sector_tag(r["Sector (JP)"]),
                "REIT" if r["Subsector (JP)"].strip() == "Healthcare Real Estate" else None)
                for r in rows}


def _legacy_title(event_row) -> str:
    label = EVENT_TYPE_LABELS.get(event_row["event_type"], event_row["event_type"])
    return f"[{label}] {event_row['ticker']}"


def _task_title(event_row) -> str:
    label = EVENT_TYPE_LABELS.get(event_row["event_type"], event_row["event_type"])
    name = short_company_name(event_row["ticker"], event_row["company_name"])
    company = f" ({name})" if name else ""
    return f"{event_row['ticker']}{company} - {label}"


# --- "When did they last hold one" -------------------------------------------------
# JP 2026-12-08: "let me know the last time they had this event. So it's relevant if
# LLY has an annual R&D day vs just one every 4 years."
# Three records, none complete on its own: this database (events it watched happen),
# the 2-year backfill export, and the past entries of the companies' own events
# calendars. `RECORDS_START` is the earliest date ANY of them was built to cover for
# every name, so "none on record" can say how far back it looked.
BACKFILL_PATH = Path(__file__).resolve().parents[2] / "exports" / "backfill_last2yr.json"
RECORDS_START = "2024-11"
_HELD_STATUSES = ("confirmed", "reminded_30", "reminded_7", "day_of", "completed", "historical")
_SAME_EVENT_DAYS = 7      # a second row a day or two off is the same event, not a prior one


def prior_events(conn: sqlite3.Connection, event_row) -> list[tuple[str, str]]:
    """Earlier marquee days for this company, newest first, as (iso_date, type)."""
    from src.discovery import ir_feeds
    ticker, start = event_row["ticker"], date.fromisoformat(event_row["start_date"])
    found: dict[str, str] = {}
    marks = ",".join("?" * len(_HELD_STATUSES))
    for r in conn.execute(
            f"SELECT start_date, event_type FROM events WHERE ticker = ? AND id != ? "
            f"AND start_date IS NOT NULL AND event_type != 'conference' "
            f"AND status IN ({marks})", (ticker, event_row["id"], *_HELD_STATUSES)):
        found.setdefault(r["start_date"], r["event_type"])
    try:
        import json
        if BACKFILL_PATH.exists():
            for r in json.loads(BACKFILL_PATH.read_text(encoding="utf-8")):
                if r.get("ticker") == ticker and r.get("start_date") \
                        and r.get("status") in _HELD_STATUSES and is_pushable(r.get("event_type", "")):
                    found.setdefault(r["start_date"], r["event_type"])
        for r in ir_feeds.load_history().get(ticker, []):
            found.setdefault(r["date"], r["event_type"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        logger.warning("prior-event records unreadable for %s: %s", ticker, exc)
    out: list[tuple[str, str]] = []
    for day in sorted(found, reverse=True):
        try:
            d = date.fromisoformat(day)
        except ValueError:
            continue
        if (start - d).days < _SAME_EVENT_DAYS:
            continue
        if out and (date.fromisoformat(out[-1][0]) - d).days < _SAME_EVENT_DAYS:
            continue
        out.append((day, found[day]))
    return out


COVERAGE_PATH = Path(__file__).resolve().parents[2] / "exports" / "company_event_coverage.json"


def event_list_coverage(ticker: str, path: Path | None = None) -> Optional[dict]:
    """How far back this company's full event list goes (`scripts/import_event_history.py`),
    so "none" can say how far back it looked instead of naming a 2-year window."""
    try:
        import json
        return json.loads((path or COVERAGE_PATH).read_text(encoding="utf-8"))["coverage"].get(ticker)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _last_held_line(event_row, prior, coverage: Optional[dict] = None) -> str:
    if coverage is None:
        coverage = event_list_coverage(event_row["ticker"])
    if not prior:
        if coverage:
            return (f"- Last held: none found back to {coverage['since'][:7]} "
                    f"({coverage['events']} dated company events checked, Fiscal.ai list)")
        return (f"- Last held: none on record (records start {RECORDS_START}; "
                "further back only where the company's calendar shows it)")
    day, etype = prior[0]
    months = round((date.fromisoformat(event_row["start_date"]) - date.fromisoformat(day)).days / 30.44)
    gap = f"{months} months earlier" if months < 18 else f"{months / 12:.1f} years earlier"
    line = f"- Last held: {day} ({EVENT_TYPE_LABELS.get(etype, etype)}), {gap}"
    if len(prior) > 1:
        line += ". Before that: " + ", ".join(d for d, _ in prior[1:4])
    return line


def _task_content(event_row, source_url: Optional[str], rationale: Optional[str],
                  sources=(), prior=()) -> str:
    """One fact per bullet (JP 2026-12-08), the key marker last and unchanged."""
    label = EVENT_TYPE_LABELS.get(event_row["event_type"], event_row["event_type"])
    parts = [f"- Company: {event_row['company_name'] or event_row['ticker']}",
             f"- Event: {label}"]
    if event_row["multi_day"] and event_row["end_date"]:
        parts.append(f"- Date: {event_row['start_date']} to {event_row['end_date']}")
    else:
        parts.append(f"- Date: {event_row['start_date']}")
    if source_url:
        source_type = sources[0]["source_type"] if sources else ""
        doc = {"8K": "SEC filing (8-K)", "IR_PAGE": "Company page",
               "PRESS_RELEASE": "Press release"}.get(source_type, "Source")
        parts.append(f"- Confirmed by: [{doc}]({source_url})")
    parts.append(_last_held_line(event_row, list(prior)))
    seen = {source_url}
    for source in sources:
        url = source["source_url"]
        if url and url not in seen:
            parts.append(f"- Also: {url}")
            seen.add(url)
    if rationale:
        # Raw source evidence stays in SQLite; the task carries the one-line reason.
        why = " ".join(rationale.rsplit("Classifier rationale: ", 1)[-1].split())
        if why:
            parts.append(f"- Why: {why}")
    parts.append("")
    parts.append(f"{KEY_MARKER}{event_key(event_row)}")
    return "\n".join(parts)


def _due_date_iso(start_date_iso: str) -> str:
    """TickTick wants ISO 8601 with timezone. 09:00 UTC = 5am ET / 4am ET (DST),
    early enough that the task shows under the right calendar day in TickTick.
    """
    return f"{start_date_iso}T09:00:00.000+0000"


# ---------------------------------------------------------------------------
# Task CRUD
# ---------------------------------------------------------------------------


def create_task(
    list_id: str,
    title: str,
    content: str,
    due_date: str,
    tags=(),
) -> str:
    payload = {
        "title": title,
        "content": content,
        "dueDate": _due_date_iso(due_date),
        "projectId": list_id,
    }
    if tags:
        payload["tags"] = _merge_tags([], *tags)
    resp = requests.post(
        f"{API_BASE}/task", headers=_headers(), json=payload, timeout=15
    )
    _check(resp, f"create task {title!r}")
    task = resp.json()
    task_id = task.get("id")
    if not task_id:
        raise TickTickError(f"create task returned no id: {task!r}")
    return task_id


def write_task(task: dict, title: str, content: str, due_date: str, tags=()) -> bool:
    """Overwrite title / content / due date on a task we already hold as a full
    object (from `list_open_tasks`). POSTs the whole object back so fields we do
    not own (checklist items, tags, priority) survive."""
    data = dict(task)
    data["title"] = title
    # Everything down to the key line is ours and is rewritten; anything JP typed
    # BELOW the key line is his and is carried across every rewrite.
    old = task.get("content") or ""
    at = old.find(KEY_MARKER)
    # Text ABOVE the generated block is kept too: the post-event takeaways live
    # there (scripts/event_materials.py), where JP reads them first.
    top = old.find(BODY_ANCHOR)
    if 0 < top < at and content.startswith(BODY_ANCHOR):
        content = old[:top] + content
    if at >= 0:
        line_end = old.find("\n", at)
        mine = old[line_end:] if line_end >= 0 else ""
        if mine.strip():
            content = content + mine
    data["content"] = content
    data["dueDate"] = _due_date_iso(due_date)
    if tags:
        data["tags"] = _merge_tags(data.get("tags"), *tags)
    if data == task:
        return False
    task_id = data["id"]
    resp = requests.post(
        f"{API_BASE}/task/{task_id}", headers=_headers(), json=data, timeout=15
    )
    _check(resp, f"update task {task_id}")
    return True


def update_task(
    list_id: str,
    task_id: str,
    title: str,
    content: str,
    due_date: str,
    open_tasks: Optional[list[dict]] = None,
    tags=(),
) -> bool:
    """Refresh title / content / due date on an existing task.

    Reads the task from the list's `/project/{id}/data` payload, NOT the
    documented single-task GET `/task/{projectId}/{taskId}`: that endpoint
    returns 404 for valid ids in practice (earnings_agent/ticktick.py
    `_find_task_in_project`, verified 8/8 on 2026-07-22), which would make every
    update look like a deleted task (Codex review r1 on board #456).

    Raises TickTickNotFound when the id is not among the OPEN tasks -- which
    means deleted OR completed; the two are indistinguishable through this API.
    """
    tasks = open_tasks if open_tasks is not None else list_open_tasks(list_id)
    for t in tasks:
        if t.get("id") == task_id:
            return write_task(t, title, content, due_date, tags=tags)
    raise TickTickNotFound(f"task {task_id} not among the list's open tasks "
                           "(completed or deleted)")


def delete_task(list_id: str, task_id: str) -> bool:
    resp = requests.delete(
        f"{API_BASE}/project/{list_id}/task/{task_id}",
        headers=_headers(),
        timeout=15,
    )
    if resp.status_code in (200, 204):
        return True
    if resp.status_code == 404:
        return False  # already gone
    _check(resp, f"delete task {task_id}")
    return False


# ---------------------------------------------------------------------------
# High-level upsert (for fan-out)
# ---------------------------------------------------------------------------


def list_open_tasks(list_id: str) -> list[dict]:
    """Every UNDONE task in the list (`GET /project/{id}/data`). TickTick offers no
    listing of completed tasks, so a task JP already ticked off is invisible here
    and would be re-created after a DB rebuild -- a known, bounded limit."""
    resp = requests.get(f"{API_BASE}/project/{list_id}/data", headers=_headers(), timeout=20)
    _check(resp, "list project tasks")
    data = resp.json() or {}
    tasks = data.get("tasks") if isinstance(data, dict) else None
    return list(tasks or [])


def _due_day(task: dict) -> Optional[date]:
    raw = task.get("dueDate") or task.get("startDate")
    if not raw:
        return None
    try:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00")).date()
    except ValueError:
        try:
            return datetime.strptime(str(raw)[:10], "%Y-%m-%d").date()
        except ValueError:
            return None


def find_existing_task(open_tasks: Iterable[dict], event_row,
                       claimed_ids: Iterable[str] = ()) -> Optional[dict]:
    """The open task that already represents this event, or None.

    1. Content carries `KEY_MARKER + event_key` -- exact, survives title changes.
    2. Legacy (tasks created before the marker, 2026-07 .. 2026-10): exact title
       (`[Investor Day] CI`, i.e. same ticker + type) AND due day within one day of
       start_date (TickTick stores all-day due dates in the list's zone, so the
       UTC day can be off by one). The title restricts the match to one ticker and
       one event type, so the window cannot adopt a different event.
    `claimed_ids` are task ids other rows already hold: a date-corrected sibling
    row's task must not be shared, or `--retire` on one row deletes the other's.
    """
    claimed = set(claimed_ids)
    key = event_key(event_row)
    marker = f"{KEY_MARKER}{key}"
    tasks = [t for t in open_tasks if t.get("id") and t.get("id") not in claimed]
    for t in tasks:
        if marker in (t.get("content") or "").splitlines():
            return t
    titles = {_task_title(event_row), _legacy_title(event_row)}
    start = date.fromisoformat(event_row["start_date"])
    for t in tasks:
        if KEY_MARKER in (t.get("content") or ""):
            continue  # an explicit different key outranks even a matching title
        if (t.get("title") or "").strip() not in titles:
            continue
        due = _due_day(t)
        if due is not None and abs((due - start).days) <= 1:
            return t
    return None


def upsert_event_task(
    conn: sqlite3.Connection,
    event_row,
    list_id: str,
    open_tasks: Optional[list[dict]] = None,
    claimed_ids: Iterable[str] = (),
    tags=(),
) -> PushResult:
    """Create, update or re-attach the TickTick task for one event row.

    Persists the id on events.ticktick_task_id. Never blind-creates: a row
    without a stored id is matched against the list's open tasks first
    (`open_tasks`, fetched once per run by the caller; fetched here if None). A
    stored id that is no longer open is left alone, never re-created (completed
    and deleted look identical through this API). Every HTTP error propagates
    so the caller counts it and retries next run (board #456).
    Raises if event_type is non-pushable (defense in depth).
    """
    if not is_pushable(event_row["event_type"]):
        raise ValueError(
            f"Refusing to push non-pushable event_type={event_row['event_type']!r} "
            "to TickTick"
        )
    if not event_row["start_date"]:
        raise ValueError("Cannot push imprecise event to TickTick — start_date is null")

    sources = [s for s in ranked_sources(conn, event_row["id"]) if s["source_url"]]
    src = sources[0] if sources else None
    source_url = src["source_url"] if src else None
    rationale = src["source_excerpt"] if src else None

    title = _task_title(event_row)
    content = _task_content(event_row, source_url, rationale, sources,
                            prior_events(conn, event_row))
    due_date = event_row["start_date"]

    def _persist(task_id: str) -> None:
        conn.execute(
            "UPDATE events SET ticktick_task_id = ? WHERE id = ?",
            (task_id, event_row["id"]),
        )
        conn.commit()

    if open_tasks is None:
        open_tasks = list_open_tasks(list_id)

    existing_id = event_row["ticktick_task_id"]
    if existing_id:
        stored = next((t for t in open_tasks if t.get("id") == existing_id), None)
        # The key carries end_date, which a later source can add; the stored task
        # then still holds the old key. Any key of this ticker on the task we
        # recorded as ours is ours, and the rewrite below brings the key up to date.
        ours = stored is not None and f"{KEY_MARKER}{event_row['ticker']}|" in (stored.get("content") or "")
        if stored is not None and not ours and find_existing_task([stored], event_row) is None:
            raise TickTickError(f"stored task {existing_id} has neither this event's marker nor matching title/date")
        try:
            changed = update_task(list_id, existing_id, title, content, due_date,
                                  open_tasks=open_tasks, tags=tags)
            logger.info("ticktick updated event_id=%s task_id=%s",
                        event_row["id"], existing_id)
            return PushResult(existing_id, "updated" if changed else "unchanged")
        except TickTickNotFound as e:
            # Completed or deleted -- the API cannot say which, and re-creating a
            # task JP ticked off is a duplicate. Keep the id; do nothing.
            logger.warning(
                "ticktick task not open for event_id=%s task_id=%s; leaving it: %s",
                event_row["id"], existing_id, e,
            )
            return PushResult(existing_id, "unchanged")

    found = find_existing_task(open_tasks, event_row, claimed_ids)
    if found is not None:
        # Update in place from the LISTED object (no single-task GET): writes the
        # marker onto a legacy task too.
        write_task(found, title, content, due_date, tags=tags)
        _persist(found["id"])
        logger.info("ticktick adopted event_id=%s task_id=%s", event_row["id"], found["id"])
        return PushResult(found["id"], "adopted")

    new_id = create_task(list_id, title, content, due_date, tags=tags)
    _persist(new_id)
    logger.info("ticktick created event_id=%s task_id=%s", event_row["id"], new_id)
    return PushResult(new_id, "created")


# ---------------------------------------------------------------------------
# Sanity / smoke tests
# ---------------------------------------------------------------------------


def rewrite_event_type(conn, old_row, new_row, list_id, open_tasks, tags=()) -> None:
    """Update an owned old/new-key task; never create or touch a hand-made task."""
    claimed = {r[0] for r in conn.execute(
        "SELECT ticktick_task_id FROM events WHERE id != ? AND ticktick_task_id IS NOT NULL",
        (new_row["id"],))}
    matches = [t for row in (old_row, new_row)
               if (t := find_existing_task(open_tasks, row, claimed)) is not None]
    if len({t["id"] for t in matches}) > 1:
        raise TickTickError("live tasks exist under both retype keys; refusing")
    if not matches:
        if old_row["ticktick_task_id"]:
            raise TickTickError("stored task not open or not owned under either retype key; check by hand")
        return
    sources = [s for s in ranked_sources(conn, new_row["id"]) if s["source_url"]]
    src = sources[0] if sources else None
    content = _task_content(new_row, src["source_url"] if src else None,
                            src["source_excerpt"] if src else None, sources,
                            prior_events(conn, new_row))
    task = matches[0]
    write_task(task, _task_title(new_row), content, new_row["start_date"], tags=tags)
    # Keep the caller's one-run snapshot current for subsequent operations.
    task.update(title=_task_title(new_row), content=content)
    conn.execute("UPDATE events SET ticktick_task_id=? WHERE id=?", (task["id"], new_row["id"]))
    conn.commit()


def smoke_test() -> None:
    """Verify auth + list lookup. Creates the list if it doesn't exist yet."""
    pid = find_or_create_list()
    print(f"TickTick OK: list {LIST_NAME!r} id={pid}")
