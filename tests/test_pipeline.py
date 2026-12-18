"""End-to-end pipeline runs (scrapers fed fixture HTML, delivery captured),
plus the timing rules that decide *when* the alert goes out."""

import datetime as dt
import re
from pathlib import Path

import pytest

import main
from src import config, investorgain_scraper, ipowatch_scraper, notifier, timing

from .conftest import IST, IW_API, ig_api

WORKFLOW = Path(__file__).resolve().parent.parent / ".github/workflows/daily_ipo.yml"


@pytest.fixture
def sent(monkeypatch):
    """Capture outgoing messages instead of calling a provider."""
    box: list[str] = []

    def fake_send(message, *, dry_run=False, **_):
        box.append(message)
        return "callmebot"

    monkeypatch.setattr(notifier, "send_whatsapp", fake_send)
    return box


def freeze(monkeypatch, hhmm, day=dt.date(2026, 10, 19)):
    moment = dt.datetime.combine(day, timing.parse_hhmm(hhmm), tzinfo=IST)
    monkeypatch.setattr(main, "now_ist", lambda: moment)
    monkeypatch.setattr(main, "today_ist", lambda: day)
    monkeypatch.setattr(investorgain_scraper, "today_ist", lambda: day)
    return moment


def feed(monkeypatch, today, *, ig=None, iw=None):
    def ig_fetch(url, **_):
        if isinstance(ig, Exception):
            raise ig
        return ig if ig is not None else ig_api(today)

    def iw_fetch(url, **_):
        if isinstance(iw, Exception):
            raise iw
        return iw if iw is not None else IW_API

    monkeypatch.setattr(investorgain_scraper, "http_get_json", ig_fetch)
    monkeypatch.setattr(ipowatch_scraper, "http_get_json", iw_fetch)


# --------------------------------------------------------------- happy path


def test_full_run_on_time_sends_once_and_marks_day(monkeypatch, sent, today):
    freeze(monkeypatch, "13:31")
    feed(monkeypatch, today)
    assert main.main([]) == main.EXIT_OK
    assert len(sent) == 1
    msg = sent[0]
    assert "Alpha Cement Industries Ltd [SME]" in msg
    assert "IPO Watch GMP: ₹54 (47.37%)" in msg
    assert "Delta Pharma Ltd [Mainboard]" in msg
    assert "sent 13:31 IST" in msg
    assert "Delayed" not in msg and "LATE" not in msg
    assert Path(".state/sent").read_text().startswith("2026-10-19 callmebot")
    assert Path("debug/run.log").exists()


def test_late_run_carries_a_banner(monkeypatch, sent, today):
    freeze(monkeypatch, "18:40")  # what the old GitHub cron actually did
    feed(monkeypatch, today)
    main.main([])
    assert sent[0].startswith("⚠️ LATE ALERT (18:40 IST)")


# --------------------------------------------------------------- failures are loud


def test_investorgain_down_still_messages_user_and_fails_run(monkeypatch, sent, today):
    freeze(monkeypatch, "13:31")
    feed(monkeypatch, today, ig=RuntimeError("Could not fetch after 3 attempts"))
    assert main.main([]) == main.EXIT_FAIL
    assert len(sent) == 1 and "InvestorGain could not be read" in sent[0]
    assert not Path(".state/sent").exists()  # a later backup run may retry


def test_ipowatch_down_degrades_gracefully(monkeypatch, sent, today):
    freeze(monkeypatch, "13:31")
    feed(monkeypatch, today, iw=RuntimeError("timeout"))
    assert main.main([]) == main.EXIT_OK
    assert "IPO Watch cross-check unavailable today" in sent[0]
    assert "Alpha Cement Industries Ltd" in sent[0]


def test_delivery_failure_exits_nonzero(monkeypatch, today):
    freeze(monkeypatch, "13:31")
    feed(monkeypatch, today)
    # no provider secrets configured at all (conftest clears them)
    assert main.main([]) == main.EXIT_FAIL
    assert not Path(".state/sent").exists()


def test_github_outputs_and_summary(monkeypatch, sent, today, tmp_path):
    out, summary = tmp_path / "out", tmp_path / "summary"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    freeze(monkeypatch, "13:31")
    feed(monkeypatch, today)
    main.main([])
    assert "reported=true" in out.read_text()
    assert "Alert sent via `callmebot` at 13:31:00 IST" in summary.read_text()


# --------------------------------------------------------------- timing rules


@pytest.mark.parametrize("arrives, expected", [
    ("09:00", "skip"),   # too early: a later backup cron will cover the day
    ("11:00", "wait"),   # sleeps until 13:40, then sends
    ("13:39", "wait"),
    ("13:40", "go"),
    ("19:30", "go"),     # very late: still sends (with a banner) rather than stay silent
])
def test_backup_gate(arrives, expected):
    now = dt.datetime.combine(dt.date(2026, 10, 19), timing.parse_hhmm(arrives), tzinfo=IST)
    assert timing.wait_plan(now, "13:40", 210)[0] == expected


def test_gate_works_from_utc_clock():
    """Runners use UTC; 08:10 UTC is 13:40 IST."""
    now_utc = dt.datetime(2026, 10, 19, 8, 10, tzinfo=dt.timezone.utc)
    assert timing.wait_plan(now_utc, "13:40", 210) == ("go", 0.0)


def test_lateness_banner_thresholds():
    day = dt.date(2026, 10, 19)
    at = lambda t: dt.datetime.combine(day, timing.parse_hhmm(t), tzinfo=IST)  # noqa: E731
    assert timing.lateness_banner(at("13:59"), "14:00", "17:00") is None
    assert "Delayed" in timing.lateness_banner(at("14:20"), "14:00", "17:00")
    assert "LATE" in timing.lateness_banner(at("17:05"), "14:00", "17:00")


def test_workflow_crons_are_weekday_mornings_ist():
    """Every backup cron must fire on an IST weekday before the 14:00 deadline."""
    crons = re.findall(r'cron:\s*"([^"]+)"', WORKFLOW.read_text())
    assert crons, "no schedule found"
    for expr in crons:
        minute, hours, _, _, dow = expr.split()
        assert dow == "1-5"
        for hour in hours.split(","):
            utc = dt.datetime(2026, 10, 19, int(hour), int(minute), tzinfo=dt.timezone.utc)
            ist = utc.astimezone(IST)
            assert ist.date() == utc.date(), f"{expr} lands on a different IST day"
            assert ist.time() < dt.time(14, 0), f"{expr} = {ist:%H:%M} IST is too late"


def test_config_reads_send_deadline_default():
    assert config.SEND_DEADLINE == "14:00"


def test_ipowatch_api_change_degrades_gracefully(monkeypatch, sent, today):
    freeze(monkeypatch, "13:31")
    feed(monkeypatch, today, iw={"status": False, "message": "changed"})
    assert main.main([]) == main.EXIT_OK
    assert "IPO Watch cross-check unavailable today" in sent[0]


def test_ipowatch_can_be_disabled(monkeypatch, sent, today):
    freeze(monkeypatch, "13:31")
    feed(monkeypatch, today, iw=AssertionError("IPO Watch must not be called"))
    monkeypatch.setattr(config, "IPOWATCH_ENABLED", False)
    assert main.main([]) == main.EXIT_OK
    assert "IPO Watch GMP" not in sent[0]       # line hidden when the source is off
    assert "unavailable" not in sent[0]


def test_ipowatch_daily_limit(monkeypatch, sent, today):
    """5 requests per IST day; the 6th run that day skips IPO Watch with a note."""
    calls = []
    freeze(monkeypatch, "13:31")
    feed(monkeypatch, today)
    real = ipowatch_scraper.http_get_json
    monkeypatch.setattr(ipowatch_scraper, "http_get_json",
                        lambda *a, **k: calls.append(k.get("retries")) or real(*a, **k))
    monkeypatch.setattr(ipowatch_scraper, "today_ist", lambda: today)
    monkeypatch.setattr(config, "IPOWATCH_DAILY_LIMIT", 5)
    for _ in range(6):
        main.main(["--dry-run"])
    assert calls == [1] * 5            # exactly 5 requests, never retried
    assert len(sent) == 6
    assert all("IPO Watch GMP: ₹54" in m for m in sent[:5])
    assert "daily limit of 5 requests reached" in sent[5]
    assert ipowatch_scraper.quota_used(today) == 5
    # next IST day the counter starts again
    tomorrow = today + dt.timedelta(days=1)
    assert ipowatch_scraper.quota_used(tomorrow) == 0


def test_ipowatch_limit_note_in_message(monkeypatch, sent, today):
    freeze(monkeypatch, "13:31")
    feed(monkeypatch, today)
    monkeypatch.setattr(ipowatch_scraper, "today_ist", lambda: today)
    monkeypatch.setattr(config, "IPOWATCH_DAILY_LIMIT", 1)
    Path(".state").mkdir(exist_ok=True)
    Path(".state/ipowatch_quota").write_text(f"{today.isoformat()} 1\n")
    assert main.main([]) == main.EXIT_OK
    assert "IPO Watch skipped: daily limit of 1 requests reached." in sent[0]
    assert "Alpha Cement Industries Ltd" in sent[0]


def test_partial_delivery_still_marks_day_sent(monkeypatch, today):
    freeze(monkeypatch, "13:31")
    feed(monkeypatch, today)

    def partial(message, **_):
        raise notifier.PartialDelivery("telegram", ["chat -100999: chat not found"])

    monkeypatch.setattr(notifier, "send_whatsapp", partial)
    assert main.main([]) == main.EXIT_FALLBACK
    assert Path(".state/sent").exists()  # no duplicate from the backup cron


# --------------------------------------------------------------- InvestorGain without GMP


def test_gmp_field_gone_sends_closing_list_without_gmp(monkeypatch, sent, today):
    payload = ig_api(today)
    for row in payload["reportTableData"]:
        del row["~gmp_percent_calc"]
    freeze(monkeypatch, "13:31")
    feed(monkeypatch, today, ig=payload, iw=AssertionError("no GMP -> no IPO Watch call"))
    assert main.main([]) == main.EXIT_OK
    msg = sent[0]
    assert "GMP not available" in msg
    for name in ("Alpha Cement Industries Ltd", "Beta Logistics Limited", "Delta Pharma Ltd",
                 "Epsilon Agro"):
        assert name in msg                      # every IPO closing today, no threshold
    assert "Gamma Foods" not in msg            # closes another day
    assert "- Price: ₹114" in msg and "- Subscription: 120.5x" in msg
    assert "InvestorGain GMP" not in msg and "IPO Watch GMP" not in msg


def test_ipowatch_line_hidden_when_disabled(monkeypatch, sent, today):
    monkeypatch.setattr(config, "IPOWATCH_ENABLED", False)
    freeze(monkeypatch, "13:31")
    feed(monkeypatch, today, iw=AssertionError("disabled"))
    assert main.main([]) == main.EXIT_OK
    assert "InvestorGain GMP: ₹55 (48.25%)" in sent[0]
    assert "IPO Watch GMP" not in sent[0]
    assert "- Subscription: 120.5x" in sent[0]


def test_investorgain_api_down_reports_and_fails(monkeypatch, sent, today):
    freeze(monkeypatch, "13:31")
    feed(monkeypatch, today, ig={"msg": 0, "error": "blocked"})
    assert main.main([]) == main.EXIT_FAIL
    assert "InvestorGain could not be read" in sent[0]
