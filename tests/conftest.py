"""⛑ REFUSE a child process whose CWD is the repo, BEFORE it is launched.

**What was measured.** 2026-09-11, `scripts/pytest_fleet_guard.py` (fleet board
#368 Phase 2) ran this suite with every write/delete outside the system temp dir
refused, and caught
`tests/test_crash_breadcrumb_wiring.py::test_a_crash_under_dunder_main_writes_the_breadcrumb`
both WRITING and DELETING `.health/crash.txt` -- the repo's real health
breadcrumb. The subprocess itself was fine; its `cwd=REPO` was not. Every health
path in this project is relative (`cli.CRASH_PATH = Path(".health")/"crash.txt"`,
`health.HEALTH_DIR = Path(".health")`, `DEFAULT_DB = "data/events.db"`), which is
correct for a GitHub Actions checkout and means a child started in the repo
writes production by default.

**Why the CWD and not the paths.** The in-process tests already solve this with
`monkeypatch.chdir(tmp_path)` (`tests/test_cli_weekly_isolation.py:229`, `:244`,
`:257`, `tests/test_health.py:94`), so the convention exists -- it just cannot
reach into a child process, where `monkeypatch` does not apply and this repo's
own guard cannot see the write. The CWD is the one lever the parent still holds,
and it is derived from `REPO` rather than from a list of paths, so it cannot go
stale the way an enumeration of `.health/`, `data/`, `exports/` would.

**Not blanket-hostile to subprocesses.** `test_conferences.py` shells out to
`scripts/build_conference_page.py` with `--db`/`--out` under `tmp_path` and needs
`cwd=REPO` for nothing in particular; it is marked `repo_cwd` so the choice is a
reviewed exception instead of the default. That marker is the whole mechanism: a
NEW test that shells out lands in `tmp_path` unless its author says otherwise out
loud.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]


def _inside_repo(cwd) -> bool:
    if cwd is None:          # inherits pytest's cwd, which IS the repo
        return True
    try:
        resolved = Path(cwd).resolve()
    except (OSError, ValueError):
        return False
    return resolved == REPO or REPO in resolved.parents


@pytest.fixture(autouse=True)
def _no_child_process_in_the_repo(request, monkeypatch):
    """A test that shells out must give the child a `tmp_path` working directory.

    Opt out with `@pytest.mark.repo_cwd` when the child genuinely needs the repo
    as its CWD *and* every path it touches is absolute and disposable.
    """
    if request.node.get_closest_marker("repo_cwd"):
        return

    def _refuse(cwd):
        raise RuntimeError(
            f"child process with the repo as its CWD refused in tests "
            f"(cwd={cwd!r}). Every health/data path in this project is relative, "
            f"so the child would write production `.health/` and `data/`. Pass "
            f"cwd=tmp_path (add the repo to PYTHONPATH so `-m src.cli` still "
            f"imports), or mark the test `@pytest.mark.repo_cwd`.")

    for name in ("run", "call", "check_call", "check_output", "Popen"):
        real = getattr(subprocess, name)

        def guarded(*args, _real=real, **kwargs):
            if _inside_repo(kwargs.get("cwd")):
                _refuse(kwargs.get("cwd"))
            return _real(*args, **kwargs)

        monkeypatch.setattr(subprocess, name, guarded)


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "repo_cwd: this test may launch a child process with the repo as its "
        "CWD (opt out of conftest._no_child_process_in_the_repo)")


@pytest.fixture(autouse=True)
def _no_live_web_search(monkeypatch, tmp_path):
    """No test reaches a search provider, fetches a cited page, or reads the REAL
    `search_cache/web_hits.json` (2026-11-13).

    `cmd_discover` picks its web source from the environment and the repo: without this,
    a discovery test on a machine with TAVILY_API_KEY set searched live, and one run on a
    Monday would have read that week's production cache. A test that needs a provider
    patches the same module attribute with its own fake.
    """
    from src.discovery import scan_perplexity, scan_tavily, web_answers, web_source, company_sources

    def _sealed(name):
        def _raise(*a, **k):
            raise AssertionError(f"a test reached the live {name}")
        return _raise

    monkeypatch.delenv("PERPLEXITY_API_KEY", raising=False)
    monkeypatch.setattr(web_source, "CACHE_PATH", tmp_path / "no_search_cache" / "web_hits.json")
    # `requests.post` itself: the Tavily scanner has no seam of its own, and its tests
    # patch this same attribute with their fakes.
    monkeypatch.setattr(scan_tavily.requests, "post", _sealed("requests.post (Tavily search)"))
    monkeypatch.setattr(scan_perplexity, "_post", _sealed("Perplexity API"))
    monkeypatch.setattr(web_answers, "_http_get", _sealed("page fetch"))
    monkeypatch.setattr(company_sources, "_get", _sealed("company page / Q4 feed fetch"))
    # The committed feed map, the committed history file and the backfill export are
    # production data: a test that read them would change with the calendar, and a
    # discovery test would write its fake history into the repo.
    from src.discovery import ir_feeds
    from src.outputs import ticktick
    monkeypatch.setattr(ir_feeds, "FEED_MAP_PATH", tmp_path / "no_feeds" / "ir_event_feeds.json")
    monkeypatch.setattr(ir_feeds, "HISTORY_PATH", tmp_path / "no_feeds" / "company_event_history.json")
    monkeypatch.setattr(ticktick, "BACKFILL_PATH", tmp_path / "no_feeds" / "backfill_last2yr.json")


# --- a fixed "today" for tests built on a real dated event (2026-12-09) ---------------
# Three tests replay Avantor's Investor Day (2026-12-08) as an UPCOMING event. They
# passed on 2026-12-08 and failed on 2026-12-09, when the real clock put the day in the
# past. A test about a dated event names its own date.
@pytest.fixture
def before_avtr_day(monkeypatch):
    import datetime as _dt
    import importlib

    class _Date(_dt.date):
        @classmethod
        def today(cls):
            return cls(2026, 11, 20)

    for name in ("src.cli", "src.state.events_repo", "src.discovery.classify", "src.discovery.ir_feeds",
                 "src.outputs.ticktick", "src.reminders", "src.digest"):
        module = importlib.import_module(name)
        if getattr(module, "date", None) is _dt.date:
            monkeypatch.setattr(module, "date", _Date)
    return _Date(2026, 11, 20)


@pytest.fixture(autouse=True)
def _no_production_event_coverage(monkeypatch, tmp_path):
    """`ticktick._last_held_line` reads exports/company_event_coverage.json. A test that
    reads the committed file changes its answer every time the history is refreshed."""
    from src.outputs import ticktick
    monkeypatch.setattr(ticktick, "COVERAGE_PATH", tmp_path / "no_coverage.json")


@pytest.fixture(autouse=True)
def _no_production_hand_task_registry(monkeypatch, tmp_path):
    """`event_materials._parse_hand` reads exports/event_materials/_hand_tasks.json; a
    test must not change its answer when JP's hand-made tasks are registered there."""
    from scripts import event_materials
    monkeypatch.setattr(event_materials, "HAND_TASKS", tmp_path / "no_hand_tasks.json")
    # the same for the hand-kept key-comp file: a test's reaction must not gain a peer
    monkeypatch.setattr(event_materials, "KEY_COMPS", tmp_path / "no_key_comps.json")
