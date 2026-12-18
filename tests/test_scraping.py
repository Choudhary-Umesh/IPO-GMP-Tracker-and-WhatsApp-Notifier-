"""Parsing, filtering, fuzzy matching and message layout — no network."""

from src import investorgain_scraper as ig
from src import ipowatch_scraper as iw
from src.formatter import build_message

from .conftest import IW_API, IW_HTML, ig_html


def test_investorgain_parses_every_row(today):
    rows = ig.parse_rows(ig_html(today))
    assert [r["name"] for r in rows] == [
        "Alpha Cement Industries Ltd", "Beta Logistics Limited", "Gamma Foods & Beverages",
        "Delta Pharma Ltd", "Epsilon Agro",
    ]
    alpha = rows[0]
    assert alpha["issue_price"] == 114 and alpha["ig_gmp"] == 55
    assert alpha["ig_gmp_pct"] == 48.25 and alpha["exchange"] == "SME"
    assert alpha["close_date"] == today
    assert rows[3]["ig_gmp_pct"] == 23.15  # computed: 250 / 1080


def test_filter_uses_ist_date_and_per_type_thresholds(today):
    selected = ig.filter_rows(ig.parse_rows(ig_html(today)), target_date=today)
    # Alpha SME 48% > 40 ✓, Delta mainboard 23% > 15 ✓, Beta 5% ✗,
    # Epsilon SME 20% (<40) ✗, Gamma closes another day ✗
    assert [r["name"] for r in selected] == ["Alpha Cement Industries Ltd", "Delta Pharma Ltd"]


def test_ipowatch_fuzzy_match():
    entries = iw.parse_entries(IW_HTML)
    match, score = iw.best_match("alpha cement industries", entries)
    assert match["name"] == "Alpha Cement" and score >= 80
    match, _ = iw.best_match("delta pharma", entries)
    assert match["gmp"] == 240
    assert iw.best_match("omega steel", entries)[0] is None


def test_message_layout_with_banner_and_notes(today):
    rows = [{"name": "Alpha", "exchange": "SME", "ig_gmp": 55, "ig_gmp_pct": 48.25,
             "iw_gmp": None, "iw_gmp_pct": None}]
    msg = build_message(rows, today, banner="⚠️ Delayed", notes=["IPO Watch down."])
    assert msg.startswith("⚠️ Delayed")
    assert "Company Name: Alpha [SME]" in msg
    assert "InvestorGain GMP: ₹55 (48.25%)" in msg
    assert "IPO Watch GMP: Not listed" in msg
    assert "ℹ️ IPO Watch down." in msg
    assert "19-Oct-2026" in msg


def test_empty_day_message(today):
    msg = build_message([], today)
    assert "Nothing to apply for" in msg


def test_ipowatch_api_parsing():
    entries = iw.parse_api(IW_API)
    assert [e["name"] for e in entries] == ["Alpha Cement", "Delta Pharma", "Zeta Textiles"]
    alpha, delta, zeta = entries
    assert alpha["gmp"] == 54 and alpha["price"] == 114 and alpha["gmp_pct"] == 47.37
    assert delta["gmp_pct"] == 22.22
    assert zeta["gmp"] == 0 and zeta["gmp_pct"] == 0.0  # "₹- (-%)" -> computed 0%
    match, score = iw.best_match("alpha cement industries", entries)
    assert match["name"] == "Alpha Cement" and score >= 80


def test_ipowatch_api_bad_shape_is_an_error():
    import pytest

    with pytest.raises(ValueError):
        iw.parse_api({"status": False, "message": "maintenance"})


def test_ipowatch_live_real_response():
    """Real ipowatch.live response captured 23 Oct 2026, matched against the
    names InvestorGain prints (with its exchange tag and status badge)."""
    import json
    from pathlib import Path

    from src.utils import normalize_name

    payload = json.loads(
        (Path(__file__).parent / "fixtures/ipowatch_live_2026-10-23.json").read_text("utf-8"))
    entries = iw.parse_api(payload)
    assert len(entries) == 7
    jio, _ = iw.best_match(normalize_name("Jio Platforms IPO O"), entries)
    assert jio["gmp"] == 245 and jio["price"] == 1119 and jio["gmp_pct"] == 21.89
    core4, _ = iw.best_match(normalize_name("Core4 Engineers BSE SME O"), entries)
    assert core4["name"] == "Core4 Engineers"



def test_investorgain_api_real_response():
    """Real data-read response captured 18 Dec 2026 (after GMP left the pages)."""
    import datetime as dt
    import json
    from pathlib import Path

    payload = json.loads(
        (Path(__file__).parent / "fixtures/investorgain_api_2026-12-18.json").read_text("utf-8"))
    rows, gmp_ok = ig.parse_api(payload)
    assert gmp_ok and len(rows) == 7
    by = {r["name"]: r for r in rows}
    assert by["Anjali Labtech"]["ig_gmp"] == 275.0 and by["Anjali Labtech"]["ig_gmp_pct"] == 51.02
    assert by["Carlsberg India"]["ig_gmp"] == 90.0
    assert by["Harit Industries"]["exchange"] == "SME"
    assert by["Transline Technologies"]["issue_price"] is None   # price "0" = not fixed yet
    assert by["Sillverton Industries"]["subscription"] == "7.66x"
    assert by["Maharaja Polyfab"]["subscription"] is None        # "-"
    day = dt.date(2026, 12, 18)
    assert ig.filter_rows(rows, target_date=day) == []           # both below threshold
    assert [r["name"] for r in ig.filter_rows(rows, target_date=day, require_gmp=False)] == [
        "Sillverton Industries", "Svatantra Microfin"]


def test_investorgain_api_url_uses_indian_financial_year():
    import datetime as dt

    assert ig.api_url(dt.date(2026, 12, 18)).endswith("/331/1/12/2026/2026-27/0/all")
    assert ig.api_url(dt.date(2027, 3, 31)).endswith("/331/1/3/2027/2026-27/0/all")
    assert ig.api_url(dt.date(2027, 4, 1)).endswith("/331/1/4/2027/2027-28/0/all")
