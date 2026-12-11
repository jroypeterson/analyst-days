"""The Monday digest email goes out once per ISO week.

2026-12-08 the scheduled run emailed the digest; 2026-12-09 a manual full
re-run (after a code fix) emailed it again. The guard is on recorded state in
the events database, not on what triggered the run, so a manual run in a week
whose scheduled run never emailed still sends.
"""
import argparse
from datetime import date

import pytest

from src import cli
from src.state.schema import init_db


@pytest.fixture
def world(tmp_path, monkeypatch):
    db = tmp_path / "e.db"
    init_db(db).close()
    sent = {"email": [], "slack": 0}

    def post_slack(conn):
        sent["slack"] += 1
        return 0

    monkeypatch.setattr(cli.slack_out, "post_monday_digest", post_slack)
    monkeypatch.setattr(cli.slack_out, "_post", lambda payload: None)
    monkeypatch.setattr(cli.gmail_out, "send_html",
                        lambda subject, body: sent["email"].append(subject) or "id1")

    def run(**over):
        args = argparse.Namespace(db=str(db), dry_run=False, no_slack=False,
                                  no_email=False, **over)
        return cli.cmd_monday_digest(args)

    return sent, run, db


def _set_today(monkeypatch, d):
    class _Date(date):
        @classmethod
        def today(cls):
            return d
    monkeypatch.setattr(cli, "date", _Date)


def test_second_run_in_the_same_week_does_not_email_again(world, monkeypatch):
    sent, run, _ = world
    _set_today(monkeypatch, date(2026, 12, 8))      # Tuesday UTC: the late cron
    assert run() == 0
    _set_today(monkeypatch, date(2026, 12, 9))      # the manual re-run
    assert run() == 0
    assert len(sent["email"]) == 1
    assert sent["slack"] == 2                       # Slack is not part of the guard


def test_next_week_emails_again(world, monkeypatch):
    sent, run, _ = world
    _set_today(monkeypatch, date(2026, 12, 13))     # Sunday, still W50
    run()
    _set_today(monkeypatch, date(2026, 12, 14))     # Monday, W51
    run()
    assert len(sent["email"]) == 2


def test_resend_flag_overrides_the_guard(world, monkeypatch):
    sent, run, _ = world
    _set_today(monkeypatch, date(2026, 12, 8))
    run()
    run(resend_email=True)
    assert len(sent["email"]) == 2


def test_a_failed_send_is_not_recorded_so_the_next_run_retries(world, monkeypatch):
    sent, run, db = world
    _set_today(monkeypatch, date(2026, 12, 8))

    def boom(subject, body):
        raise RuntimeError("gmail down")

    monkeypatch.setattr(cli.gmail_out, "send_html", boom)
    assert run() == 1
    conn = init_db(db)
    try:
        assert cli._digest_emailed_week(conn) is None
    finally:
        conn.close()
    monkeypatch.setattr(cli.gmail_out, "send_html",
                        lambda subject, body: sent["email"].append(subject) or "id2")
    assert run() == 0
    assert len(sent["email"]) == 1


def test_no_email_and_dry_run_record_nothing(world, monkeypatch):
    sent, run, db = world
    _set_today(monkeypatch, date(2026, 12, 8))
    args = argparse.Namespace(db=str(db), dry_run=True, no_slack=False, no_email=False)
    assert cli.cmd_monday_digest(args) == 0
    args = argparse.Namespace(db=str(db), dry_run=False, no_slack=True, no_email=True)
    assert cli.cmd_monday_digest(args) == 0
    conn = init_db(db)
    try:
        assert cli._digest_emailed_week(conn) is None
    finally:
        conn.close()
    assert sent["email"] == []
    run()                                            # and the real run still sends
    assert len(sent["email"]) == 1
