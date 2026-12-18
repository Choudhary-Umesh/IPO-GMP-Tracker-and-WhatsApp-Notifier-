#!/usr/bin/env python3
"""Data-accuracy audit tool. Sends nothing, writes nothing to the real DB.

Shows every row both sites returned, the raw cell text next to the value the
parser extracted from it, and the reason each row passed or failed the filter —
so you can put this terminal window next to the website and compare.

    python verify.py                    # fetch both sites live and audit
    python verify.py --save             # also save raw JSON + CSV to debug/
    python verify.py --date 2026-08-20  # audit against a different "today"
    python verify.py --offline          # re-parse previously saved JSON (no network)

IPO Watch is only queried when IPOWATCH_ENABLED=true (it counts toward the
daily limit).
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import logging
import sys
from pathlib import Path
from typing import Any, Optional

from src import investorgain_scraper as ig
from src import ipowatch_scraper as iw
from src.config import (
    DEBUG_DIR,
    FUZZY_THRESHOLD,
    IPOWATCH_API_URL,
    IPOWATCH_ENABLED,
    IPOWATCH_URL,
    MIN_GMP_PCT_MAINBOARD,
    MIN_GMP_PCT_SME,
)
from src.formatter import build_message
from src.utils import http_get_json, today_ist

GREEN, RED, YELLOW, DIM, BOLD, RESET = (
    "\033[92m", "\033[91m", "\033[93m", "\033[2m", "\033[1m", "\033[0m"
)


def hr(char: str = "─", width: int = 100) -> str:
    return char * width


def title(text: str) -> None:
    print(f"\n{BOLD}{text}{RESET}\n{hr()}")


def cut(text: Optional[str], width: int) -> str:
    text = (text or "").replace("\n", " ").strip() or "-"
    return text if len(text) <= width else text[: width - 1] + "…"


def num(value: Optional[float]) -> str:
    if value is None:
        return "-"
    return f"{value:.0f}" if float(value).is_integer() else f"{value:.2f}"


# --------------------------------------------------------------------------- #
# Loading
# --------------------------------------------------------------------------- #


def load_ipowatch(*, offline: bool, save: bool) -> list[dict[str, Any]]:
    """IPO Watch rows from its JSON API (or the copy saved by --save)."""
    import json

    path = DEBUG_DIR / "ipowatch.json"
    if offline:
        if not path.exists():
            sys.exit(f"{RED}No saved JSON at {path}. Run once with --save first.{RESET}")
        print(f"{DIM}Reading saved JSON from {path}{RESET}")
        payload = json.loads(path.read_text(encoding="utf-8"))
    else:
        try:
            used = iw._take_quota()  # counts toward IPOWATCH_DAILY_LIMIT
        except iw.QuotaExceeded as exc:
            sys.exit(f"{RED}{exc}. Use --offline to re-check saved data.{RESET}")
        print(f"{DIM}IPO Watch request {used} of today's limit{RESET}")
        payload = http_get_json(IPOWATCH_API_URL, referer=IPOWATCH_URL, retries=1)
        print(f"{DIM}Fetched IPO Watch API {IPOWATCH_API_URL}{RESET}")
        if save:
            DEBUG_DIR.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"{DIM}Saved raw JSON to {path}{RESET}")
    return iw.parse_api(payload)


def write_csv(name: str, rows: list[dict[str, Any]], fields: list[str]) -> None:
    if not rows:
        return
    DEBUG_DIR.mkdir(parents=True, exist_ok=True)
    path = DEBUG_DIR / f"{name}.csv"
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    print(f"{DIM}Wrote {path} — open in Excel/Numbers to compare against the site{RESET}")


# --------------------------------------------------------------------------- #
# Section 1: InvestorGain API
# --------------------------------------------------------------------------- #


def load_investorgain(target: dt.date, *, offline: bool,
                      save: bool) -> tuple[list[dict[str, Any]], bool]:
    """InvestorGain rows from its JSON API (or the copy saved by --save)."""
    import json

    path = DEBUG_DIR / "investorgain.json"
    if offline:
        if not path.exists():
            sys.exit(f"{RED}No saved JSON at {path}. Run once with --save first.{RESET}")
        print(f"{DIM}Reading saved JSON from {path}{RESET}")
        payload = json.loads(path.read_text(encoding="utf-8"))
    else:
        url = ig.api_url(target)
        payload = http_get_json(url, referer="https://www.investorgain.com/")
        print(f"{DIM}Fetched {url}{RESET}")
        if save:
            DEBUG_DIR.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"{DIM}Saved raw JSON to {path}{RESET}")
    rows, gmp_ok = ig.parse_api(payload)
    title("1. INVESTORGAIN API")
    print(f"Rows: {len(rows)}   GMP field: "
          + (f"{GREEN}present{RESET}" if gmp_ok else
             f"{RED}MISSING — alert will be sent without GMP{RESET}"))
    return rows, gmp_ok


# --------------------------------------------------------------------------- #
# Section 2: row-by-row extraction
# --------------------------------------------------------------------------- #


def verdict(row: dict[str, Any], target: dt.date) -> tuple[str, str]:
    if row["close_date"] is None:
        return RED, "date unparsed"
    if row["close_date"] != target:
        return DIM, f"closes {row['close_date'].strftime('%d-%b')}"
    limit = ig.threshold_for(row.get("exchange"))
    pct = row.get("ig_gmp_pct")
    if pct is None:
        return RED, "no GMP%"
    if pct <= limit:
        return YELLOW, f"GMP {pct:.1f}% ≤ {limit:.0f}% ({row.get('exchange')})"
    return GREEN, f"✅ SELECTED (> {limit:.0f}%)"


def audit_investorgain(rows: list[dict[str, Any]], target: dt.date,
                       gmp_ok: bool) -> list[dict[str, Any]]:
    title(f"2. INVESTORGAIN — all {len(rows)} rows (raw value → extracted value)")
    print(
        f"{'Company':<28}{'Type':<11}{'Price':<8}{'GMP':<8}{'GMP%':<8}"
        f"{'Open':<10}{'Close':<10}{'→Parsed':<12}Verdict"
    )
    print(hr())

    for row in rows:
        colour, note = verdict(row, target)
        parsed_close = row["close_date"].strftime("%d-%b-%y") if row["close_date"] else "FAIL"
        print(
            f"{colour}{cut(row['name'], 27):<28}"
            f"{cut(row.get('exchange'), 10):<11}"
            f"{num(row['issue_price']):<8}{num(row['ig_gmp']):<8}"
            f"{num(row['ig_gmp_pct']):<8}"
            f"{cut(row.get('raw_open'), 9):<10}{cut(row['raw_close'], 9):<10}"
            f"{parsed_close:<12}{note}{RESET}"
        )

    selected = ig.filter_rows(rows, target_date=target, require_gmp=gmp_ok)
    print(hr())
    print(f"Today (IST target date): {BOLD}{target.strftime('%d-%b-%Y')}{RESET}")
    sme = sum(1 for r in selected if (r.get("exchange") or "") == "SME")
    print(f"Thresholds: {BOLD}SME > {MIN_GMP_PCT_SME:.0f}%{RESET}, "
          f"{BOLD}Mainboard > {MIN_GMP_PCT_MAINBOARD:.0f}%{RESET}")
    print(f"Rows parsed: {len(rows)}   Closing today: "
          f"{sum(1 for r in rows if r['close_date'] == target)}   "
          f"{GREEN}Selected: {len(selected)} ({sme} SME, {len(selected) - sme} Mainboard){RESET}")

    print(f"\n{BOLD}CHECK:{RESET}")
    print("  • The Type column says SME for SME/BSE-SME/NSE-SME rows only")
    print("  • Open/Close dates match investorgain.com's live IPO list")
    print("  • GMP is rebuilt from the API's GMP % (site no longer shows GMP)")
    print("  • No 'FAIL' in the →Parsed close column")
    return rows


# --------------------------------------------------------------------------- #
# Section 3: cross-validation
# --------------------------------------------------------------------------- #


def audit_ipowatch(entries: list[dict[str, Any]],
                   selected: list[dict[str, Any]]) -> list[dict[str, Any]]:
    title(f"3. IPO WATCH — all {len(entries)} rows parsed")
    print(f"{'Company':<38}{'GMP cell':<14}{'→Used':<9}{'Price':<10}{'Gain%'}")
    print(hr("·"))
    for e in entries:
        print(
            f"{cut(e['name'], 37):<38}{cut(e['raw_gmp'], 13):<14}"
            f"{num(e['gmp']):<9}{num(e['price']):<10}{num(e['gmp_pct'])}"
        )

    title(f"4. FUZZY NAME MATCHING (threshold {FUZZY_THRESHOLD}, engine: {iw._MATCHER})")
    if not selected:
        print(f"{DIM}No IPOs selected in step 2, so nothing to match today.{RESET}")
        return entries

    print(f"{'InvestorGain name':<34}{'→ IPO Watch match':<34}{'Score':<8}Result")
    print(hr("·"))
    for row in selected:
        match, score = iw.best_match(row["normalized_name"], entries)
        if match:
            colour, result = GREEN, "matched"
        elif score >= FUZZY_THRESHOLD - 15:
            colour, result = YELLOW, f"below threshold — try FUZZY_THRESHOLD={int(score) - 5}"
        else:
            colour, result = DIM, "not on IPO Watch"
        print(
            f"{colour}{cut(row['name'], 33):<34}"
            f"{cut(match['name'] if match else '—', 33):<34}"
            f"{score:<8.1f}{result}{RESET}"
        )

    print(f"\n{BOLD}CHECK:{RESET} every yellow row is a name that IS on ipowatch.live but")
    print("scored too low. Lower FUZZY_THRESHOLD if you see these repeatedly.")
    return entries


# --------------------------------------------------------------------------- #
# Section 4: final message
# --------------------------------------------------------------------------- #


def audit_message(selected: list[dict[str, Any]], entries: list[dict[str, Any]],
                  target: dt.date, gmp_ok: bool) -> None:
    enriched: list[dict[str, Any]] = []
    for row in selected:
        match, _ = iw.best_match(row["normalized_name"], entries)
        enriched.append(
            {
                **row,
                "iw_gmp": match["gmp"] if match else None,
                "iw_gmp_pct": match["gmp_pct"] if match else None,
            }
        )

    title("5. MESSAGE THAT WOULD BE SENT (nothing was actually sent)")
    print(build_message(enriched, target, gmp_available=gmp_ok,
                        show_ipowatch=IPOWATCH_ENABLED))


# --------------------------------------------------------------------------- #


def main() -> int:
    p = argparse.ArgumentParser(description="Audit scraped IPO data accuracy")
    p.add_argument("--save", action="store_true", help="save raw HTML and CSV to debug/")
    p.add_argument("--offline", action="store_true", help="re-parse saved HTML, no network")
    p.add_argument("--date", help="treat this YYYY-MM-DD as today")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )

    target = dt.date.fromisoformat(args.date) if args.date else today_ist()

    print(f"{BOLD}IPO DATA AUDIT{RESET}  ({'offline' if args.offline else 'live fetch'})")

    rows, gmp_ok = load_investorgain(target, offline=args.offline, save=args.save)
    rows = audit_investorgain(rows, target, gmp_ok)
    selected = ig.filter_rows(rows, target_date=target, require_gmp=gmp_ok)
    if args.save:
        write_csv("investorgain", rows,
                  ["name", "raw_price", "issue_price", "raw_gmp", "ig_gmp",
                   "ig_gmp_pct", "raw_close", "close_date", "subscription"])

    entries: list[dict[str, Any]] = []
    if IPOWATCH_ENABLED and gmp_ok:
        entries = audit_ipowatch(load_ipowatch(offline=args.offline, save=args.save), selected)
        if args.save:
            write_csv("ipowatch", entries,
                      ["name", "raw_gmp", "gmp", "raw_price", "price", "gmp_pct"])
    else:
        print(f"\n{DIM}IPO Watch skipped (IPOWATCH_ENABLED is false or no GMP today).{RESET}")

    audit_message(selected, entries, target, gmp_ok)
    print(f"\n{DIM}No WhatsApp message was sent and the production DB was untouched.{RESET}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
