"""Calm, structured passenger-facing alert templates."""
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
) -> Tuple[str, str]:
    head = HEADLINES.get(state, "Connection update")
    if why.startswith("platform changed:") and platform_changes:
        summary = ", ".join(
            f"Train {pc.get('train', '?')} (PF {pc.get('from', '?')} → PF {pc.get('to', '?')})"
            for pc in platform_changes
        )
        subject = f"Fog Mode: Platform change — {summary}"
    elif state == "DISRUPTED":
        subject = f"Fog Mode: {head} (DISRUPTED)"
    elif p is not None:
        pct = round(p * 100)
        subject = f"Fog Mode: {head} ({pct}%)"
    else:
        subject = f"Fog Mode: {head}"

    buffer_min = round(float(trip["gapMin"]) - float(trip["mctMin"]))
    stale_text = f"Last update {round(stale_min)} min ago." if stale_min is not None else "Update age unavailable."
    lines: List[str] = []

    if state == "DISRUPTED":
        lines.append(f"{head}.")
        lines.append(
            DISRUPTION_LABELS.get(
                disruption_reason or "",
                "An operational disruption affects one or more trains on your itinerary.",
            )
        )
        lines.append(f"({stale_text})")
    else:
        score_text = f"uncalibrated risk score {round(p * 100)}%" if p is not None else "risk score unavailable"
        lines.append(f"{head} ({score_text}).")
        if mu_feeder is not None:
            lines.append(
                f"Feeder train {trip['leg1']['train']} is expected ~{round(mu_feeder)} min late "
                f"at {trip['transferStn']}; your planned buffer is ~{buffer_min} min. "
                f"({stale_text})"
            )
        else:
            lines.append(
                f"Feeder train {trip['leg1']['train']} delay estimate is currently unavailable. "
                f"({stale_text})"
            )

    if mu_conn is not None and mu_conn > 0 and state != "DISRUPTED":
        lines.append(
            f"Connecting train {trip['leg2']['train']} is also estimated ~{round(mu_conn)} min late, "
            "which is factored into this score."
        )
    elif conditional_on_leg2_schedule and state != "DISRUPTED":
        lines.append(
            f"Note: live status for connecting train {trip['leg2']['train']} is unavailable; "
            "this score is conditional on scheduled departure."
        )
    if uncertainty_level in ("HIGH", "INSUFFICIENT_DATA") and state != "DISRUPTED":
        lines.append(f"Uncertainty is currently {uncertainty_level.replace('_', ' ').lower()}.")
    if visibility_m is not None:
        fog_cat = trip.get("effectiveFog", trip.get("fog", "dense"))
        partial_tag = " — partial coverage, do not assume confirmed clear" if weather_is_partial else ""
        lines.append(f"Route forecast visibility ahead: ~{round(visibility_m)} m ({fog_cat}{partial_tag}).")
    if weather_warning:
        lines.append(weather_warning)
    if status_unknown or why.startswith("train operational status unknown"):
        lines.append(
            "Operational status for at least one train is currently unknown. "
            "Do not assume the train is running on schedule — verify live status officially."
        )
    if why.startswith("feed silent"):
        lines.append("Train updates have been silent for 45+ minutes, so this estimate is less certain.")
    if platform_changes:
        kind_labels = {
            "observed": "live observation",
            "estimated": "estimated — confirm on station boards",
            "simulated": "simulated",
        }
        for pc in platform_changes:
            k_lbl = kind_labels.get(str(pc.get("kind") or "").lower(), "unverified source")
            lines.append(
                f"Platform change ({k_lbl}): Train {pc.get('train', '?')} at {pc.get('station', trip.get('transferStn', '?'))} "
                f"moved from PF {pc.get('from', '?')} to PF {pc.get('to', '?')} — verify on station display boards."
            )
    if state in ("AT_RISK", "CRITICAL", "DISRUPTED"):
        if options:
            parts = []
            for o in options:
                tag = "unverified" if not o.get("statusVerified") else "verified"
                if o.get("isDemoData"):
                    tag = f"demo, {tag}"
                margin = o.get("marginStatus")
                margin_str = f", {margin.lower()} margin" if margin else ""
                parts.append(f"{o['depLabel']} {o['name']} (wait {o['waitMin']} min{margin_str}; {tag})")
            lines.append(f"Next options from {trip['transferStn']}: {'; '.join(parts)}")
        elif recommendation_note:
            lines.append(recommendation_note)
    lines.append(
        "Advisory only (uncalibrated heuristic score, not a calibrated probability) — "
        "verify live status and seat availability on official railway channels."
    )
    return subject, "\n".join(lines)
