"""Builds the WhatsApp message body in the exact requested format."""

from __future__ import annotations

import datetime as dt
from typing import Any, Optional

from .config import APP_VERSION, IST, MIN_GMP_PCT_MAINBOARD, MIN_GMP_PCT_SME

SEPARATOR = "---------------------------------"


def _money(value: Optional[float]) -> str:
    if value is None:
        return "N/A"
    return f"₹{value:.0f}" if float(value).is_integer() else f"₹{value:.2f}"


def _pct(value: Optional[float]) -> str:
    return "N/A" if value is None else f"{value:.2f}%"


def _line(label: str, gmp: Optional[float], pct: Optional[float]) -> str:
    if gmp is None and pct is None:
        return f"- {label}: Not listed"
    return f"- {label}: {_money(gmp)} ({_pct(pct)})"


def build_message(
    rows: list[dict[str, Any]],
    run_date: dt.date,
    run_time: Optional[dt.datetime] = None,
    *,
    banner: Optional[str] = None,
    notes: Optional[list[str]] = None,
    gmp_available: bool = True,
    show_ipowatch: bool = True,
) -> str:
    """Render the daily alert. `rows` are SQLite records enriched by Step 2.
    `banner` goes on top (e.g. a late-delivery warning); `notes` list data
    problems (e.g. IPO Watch unavailable) just above the footer.
    gmp_available=False renders the no-GMP version: every IPO closing today,
    with price and subscription, and no GMP filter line."""
    stamp = (run_time or dt.datetime.now(IST)).astimezone(IST).strftime("%H:%M")
    if gmp_available:
        header = (
            f"📈 IPOs Closing TODAY ({run_date.strftime('%d-%b-%Y')})\n"
            f"Filter: SME above {MIN_GMP_PCT_SME:.0f}% | Mainboard above "
            f"{MIN_GMP_PCT_MAINBOARD:.0f}%"
        )
    else:
        header = (
            f"📈 IPOs Closing TODAY ({run_date.strftime('%d-%b-%Y')})\n"
            "GMP not available (InvestorGain stopped publishing it) — "
            "showing every IPO closing today."
        )
    if banner:
        header = f"{banner}\n\n{header}"
    note_text = "".join(f"ℹ️ {n}\n" for n in (notes or []))

    if not rows:
        empty = ("No IPO closing today crosses its GMP threshold. Nothing to apply for."
                 if gmp_available else "No IPO closes today.")
        return (
            f"{header}\n\n"
            f"{empty}\n"
            f"{note_text}"
            f"{SEPARATOR}\n"
            f"IPO Tracker v{APP_VERSION} · sent {stamp} IST"
        )

    blocks: list[str] = []
    for row in rows:
        lines = [f"Company Name: {row['name']} [{row.get('exchange') or '?'}]"]
        if gmp_available:
            lines.append(_line("InvestorGain GMP", row.get("ig_gmp"), row.get("ig_gmp_pct")))
            if show_ipowatch:
                lines.append(_line("IPO Watch GMP", row.get("iw_gmp"), row.get("iw_gmp_pct")))
        else:
            lines.append(f"- Price: {_money(row.get('issue_price')) if row.get('issue_price') else 'TBA'}")
        if row.get("subscription"):
            lines.append(f"- Subscription: {row['subscription']}")
        lines.append(SEPARATOR)
        blocks.append("\n".join(lines))

    footer = (
        f"{note_text}"
        + "⚠️ Apply before the cut-off (usually 5 PM)."
        + (" GMP is unofficial, unregulated data — not investment advice.\n" if gmp_available else "\n")
        + f"IPO Tracker v{APP_VERSION} · sent {stamp} IST"
    )
    return f"{header}\n\n" + "\n\n".join(blocks) + f"\n\n{footer}"
