"""Formal, structured, passenger-facing alert templates for Amazon SNS Gmail delivery."""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

_SNS_SUBJECT_MAX_LEN = 99  # AWS SNS Publish requires strictly < 100 ASCII characters


def sanitize_sns_subject(subject: str) -> str:
    """Sanitize an SNS email Subject to valid printable ASCII (< 100 chars, no line breaks).

    AWS SNS rejects `Publish` calls with `InvalidParameterException` if `Subject` contains
    non-ASCII characters (such as em-dash `—` or arrow `→`), control characters/newlines,
    or is >= 100 characters long.
    """
    text = str(subject or "")
    text = (
        text.replace("\u2014", "-")
        .replace("\u2013", "-")
        .replace("\u2192", "->")
        .replace("\u2026", "...")
        .replace("\r", " ")
        .replace("\n", " ")
    )
    ascii_only = "".join(ch if 32 <= ord(ch) <= 126 else " " for ch in text)
    cleaned = re.sub(r"\s+", " ", ascii_only).strip()
    if not cleaned:
        cleaned = "Fog Mode: Connection update"
    return cleaned[:_SNS_SUBJECT_MAX_LEN].rstrip()


HEADLINES = {
    "UNKNOWN": "Train status unavailable — verify live updates",
    "WATCH": "Keep an eye on your connection",
    "AT_RISK": "Your connection is at risk",
    "CRITICAL": "Your connection is at high risk",
    "DISRUPTED": "Your journey is disrupted",
    "SAFE": "All clear — your connection looks achievable",
}

VERDICT_LABELS = {
    "SAFE": "CATCHABLE — Your connecting train appears comfortably reachable.",
    "WATCH": "MONITOR CLOSELY — Reachable now, but developing delay or fog reduces buffer.",
    "AT_RISK": "RISK OF MISSING — You may miss your connecting train; review backup options below.",
    "CRITICAL": "LIKELY TO MISS — High probability of missing your connecting train; plan a backup now.",
    "DISRUPTED": "JOURNEY DISRUPTED — A cancellation or short-termination impacts your itinerary.",
    "UNKNOWN": "STATUS UNCONFIRMED — Live operational data is incomplete; verify officially.",
}

DISRUPTION_LABELS = {
    "leg1_cancelled": "Feeder train has been cancelled.",
    "leg2_cancelled": "Connecting train has been cancelled.",
    "leg1_short_terminated": "Feeder train is short-terminated before reaching the transfer station.",
    "leg2_short_terminated": "Connecting train is short-terminated and cannot be confirmed to complete your onward journey.",
    "both_trains_cancelled": "Both the feeder and connecting trains have been cancelled.",
    "both_trains_short_terminated": "Both the feeder and connecting trains are short-terminated.",
    "leg1_cancelled_and_leg2_short_terminated": (
        "Feeder train is cancelled and the connecting train is short-terminated."
    ),
    "leg1_short_terminated_and_leg2_cancelled": (
        "Feeder train is short-terminated before the transfer station and the connecting train is cancelled."
    ),
}


def render_alert(
    trip: Dict[str, Any],
    state: str,
    p: Optional[float],
    why: str,
    mu_feeder: Optional[float],
    stale_min: Optional[float],
    options: List[Dict[str, Any]],
    mu_conn: Optional[float] = None,
    visibility_m: Optional[float] = None,
    disruption_reason: Optional[str] = None,
    conditional_on_leg2_schedule: bool = False,
    uncertainty_level: Optional[str] = None,
    status_unknown: bool = False,
    recommendation_note: Optional[str] = None,
    weather_warning: Optional[str] = None,
    weather_is_partial: bool = False,
    platform_changes: Optional[List[Dict[str, Any]]] = None,
    alert_number: Optional[int] = None,
    max_alerts: Optional[int] = None,
) -> Tuple[str, str]:
    head = HEADLINES.get(state, "Connection update")
    leg1 = trip.get("leg1") or {}
    leg2 = trip.get("leg2") or {}
    t1_no = str(leg1.get("train") or "Train 1")
    t2_no = str(leg2.get("train") or "Train 2")
    stn = str(trip.get("transferStn") or "Interchange")
    dest = str(trip.get("destStn") or "")
    board = str(leg1.get("boardingStn") or leg1.get("origin") or "")
    j_date = str(leg1.get("date") or "")

    if why.startswith("platform changed:") and platform_changes:
        summary = ", ".join(
            f"Train {pc.get('train', '?')} (PF {pc.get('from', '?')} -> PF {pc.get('to', '?')})"
            for pc in platform_changes
        )
        subject = f"Fog Mode Advisory: Platform change - {summary}"
    elif state == "DISRUPTED":
        subject = f"Fog Mode Advisory: {head} (DISRUPTED) - {t1_no} to {t2_no} at {stn}"
    elif p is not None:
        pct = round(p * 100)
        subject = f"Fog Mode Advisory: {head} ({pct}%) - {t1_no} -> {t2_no} at {stn}"
    else:
        subject = f"Fog Mode Advisory: {head} - {t1_no} -> {t2_no} at {stn}"

    gap_min = round(float(trip.get("gapMin", 0)))
    mct_min = round(float(trip.get("mctMin", 0)))
    buffer_min = gap_min - mct_min
    stale_text = f"Last update {round(stale_min)} min ago." if stale_min is not None else "Update age unavailable."
    route_str = f"{board} -> {stn}" if board else stn
    if dest:
        route_str = f"{route_str} -> {dest}"

    notif_tag = ""
    if alert_number is not None:
        if max_alerts is not None:
            notif_tag = f"Notification #{int(alert_number)} of {int(max_alerts)}"
        else:
            notif_tag = f"Notification #{int(alert_number)}"

    lines: List[str] = [
        "================================================================",
        "FOG MODE | RAILWAY CONNECTION PROTECTION ADVISORY",
        f"{notif_tag}  |  Interchange: {stn}" if notif_tag else f"Interchange Station: {stn}",
        "================================================================",
        "",
        "Dear Passenger,",
        "",
    ]

    # SECTION 1: CONNECTION STATUS & VERDICT
    lines.append("1. CONNECTION RISK VERDICT")
    lines.append("----------------------------------------------------------------")
    if state == "DISRUPTED":
        lines.append(f"   Status      : DISRUPTED - {head}.")
        lines.append(
            "   Details     : "
            + DISRUPTION_LABELS.get(
                disruption_reason or "",
                "An operational disruption affects one or more trains on your itinerary.",
            )
        )
    else:
        score_text = f"uncalibrated risk score {round(p * 100)}%" if p is not None else "risk score unavailable"
        lines.append(f"   Status      : {state} - {head} ({score_text}).")
        lines.append(f"   Assessment  : {VERDICT_LABELS.get(state, VERDICT_LABELS['UNKNOWN'])}")
    if why:
        lines.append(f"   Alert Reason: {why}")
    if uncertainty_level in ("HIGH", "INSUFFICIENT_DATA") and state != "DISRUPTED":
        lines.append(f"   Uncertainty : Currently {uncertainty_level.replace('_', ' ').lower()}.")
    lines.append("")

    # SECTION 2: JOURNEY & LIVE TRAIN STATUS
    lines.append("2. JOURNEY & TRAIN DELAY SUMMARY")
    lines.append("----------------------------------------------------------------")
    if j_date:
        lines.append(f"   Journey Date: {j_date}")
    lines.append(f"   Route       : {route_str}")
    lines.append(f"   Transfer Gap: {gap_min} min scheduled | ~{mct_min} min walk | ~{buffer_min} min spare buffer")
    if mu_feeder is not None and state != "DISRUPTED":
        sched_arr = str(leg1.get("schedArr") or "")
        arr_note = f" (Sched. {sched_arr})" if sched_arr else ""
        lines.append(
            f"   Train 1     : {t1_no}{arr_note} - Feeder train {t1_no} is expected ~{round(mu_feeder)} min late "
            f"at {stn}; your planned buffer is ~{buffer_min} min."
        )
    elif state != "DISRUPTED":
        lines.append(f"   Train 1     : {t1_no} - Feeder train {t1_no} delay estimate is currently unavailable.")

    if mu_conn is not None and mu_conn > 0 and state != "DISRUPTED":
        sched_dep = str(leg2.get("schedDep") or "")
        dep_note = f" (Sched. {sched_dep})" if sched_dep else ""
        lines.append(
            f"   Train 2     : {t2_no}{dep_note} - Connecting train {t2_no} is also estimated ~{round(mu_conn)} min late, "
            "which is factored into this score."
        )
    elif conditional_on_leg2_schedule and state != "DISRUPTED":
        lines.append(
            f"   Train 2     : {t2_no} - Note: live status for connecting train {t2_no} is unavailable; "
            "this score is conditional on scheduled departure."
        )
    elif state != "DISRUPTED":
        sched_dep = str(leg2.get("schedDep") or "")
        dep_note = f" (Sched. {sched_dep})" if sched_dep else ""
        lines.append(f"   Train 2     : {t2_no}{dep_note} - Running near schedule.")

    # Historical context summary if present on trip
    hist = trip.get("historicalContext") or {}
    h1 = hist.get("leg1") if isinstance(hist, dict) else None
    if isinstance(h1, dict) and h1.get("available") and h1.get("medianMin") is not None:
        lines.append(
            f"   Historical  : Train {t1_no} prior ({h1.get('matchLevel', 'route')}, n={h1.get('count', '?')}) "
            f"median +{round(float(h1['medianMin']))} min, p90 +{round(float(h1.get('p90Min') or h1['medianMin']))} min."
        )

    lines.append(f"   Data Age    : {stale_text}")
    if status_unknown or why.startswith("train operational status unknown"):
        lines.append(
            "   Notice      : Operational status for at least one train is currently unknown. "
            "Do not assume the train is running on schedule - verify live status officially."
        )
    if why.startswith("feed silent"):
        lines.append(
            "   Notice      : Train updates have been silent for 45+ minutes, so this estimate is less certain."
        )
    if platform_changes:
        kind_labels = {
            "observed": "live observation",
            "estimated": "estimated - confirm on station boards",
            "simulated": "simulated",
        }
        for pc in platform_changes:
            k_lbl = kind_labels.get(str(pc.get("kind") or "").lower(), "unverified source")
            lines.append(
                f"   Platform    : Platform change ({k_lbl}): Train {pc.get('train', '?')} at "
                f"{pc.get('station', stn)} moved from PF {pc.get('from', '?')} to PF {pc.get('to', '?')} "
                "- verify on station display boards."
            )
    lines.append("")

    # SECTION 3: ROUTE FOG & VISIBILITY
    if visibility_m is not None or weather_warning:
        lines.append("3. ROUTE FOG & VISIBILITY INTELLIGENCE")
        lines.append("----------------------------------------------------------------")
        if visibility_m is not None:
            fog_cat = trip.get("effectiveFog", trip.get("fog", "dense"))
            partial_tag = " - partial coverage, do not assume confirmed clear" if weather_is_partial else ""
            lines.append(f"   Visibility  : Route forecast visibility ahead: ~{round(visibility_m)} m ({fog_cat}{partial_tag}).")
        if weather_warning:
            lines.append(f"   Weather Note: {weather_warning}")
        lines.append("")

    # SECTION 4: BACKUP CONNECTING TRAINS & STAY OPTIONS
    if state in ("AT_RISK", "CRITICAL", "DISRUPTED"):
        lines.append("4. RECOMMENDED ACTION & BACKUP CONNECTING TRAINS")
        lines.append("----------------------------------------------------------------")
        if options:
            lines.append(f"   Next options from {stn}:")
            for idx, o in enumerate(options, start=1):
                tag = "unverified" if not o.get("statusVerified") else "verified"
                if o.get("isDemoData"):
                    tag = f"demo, {tag}"
                margin = o.get("marginStatus")
                margin_str = f", {margin.lower()} margin" if margin else ""
                dep_date = f" ({o['depDate']})" if o.get("depDate") else ""
                lines.append(
                    f"     {idx}. {o['depLabel']}{dep_date} - {o.get('train', '')} {o['name']} "
                    f"(wait {o['waitMin']} min{margin_str}; {tag})"
                )
        elif recommendation_note:
            lines.append(f"   {recommendation_note}")
        lines.append(
            f"   Waiting Stay: If you miss Train {t2_no} or face a long wait at {stn}, "
            "you can check IRCTC Retiring Rooms (https://www.rr.irctc.co.in/home) or nearby hotels in the Fog Mode dashboard."
        )
        lines.append("")

    # FORMAL CLOSING & DISCLAIMER
    lines.extend(
        [
            "----------------------------------------------------------------",
            "Advisory only (uncalibrated heuristic score, not a calibrated probability) - "
            "verify live status and seat availability on official railway channels (NTES / IRCTC).",
            "",
            "Regards,",
            "Fog Mode - Automated Railway Connection Protection System",
            "================================================================",
        ]
    )
    return subject, "\n".join(lines)
