"""Passenger-facing railway connection advisory templates for Amazon SNS plain-text email delivery."""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

_SNS_SUBJECT_MAX_LEN = 99  # AWS SNS Publish requires strictly < 100 ASCII characters


def sanitize_sns_subject(subject: str) -> str:
    """Sanitize an SNS email Subject to valid printable ASCII (< 100 chars, no line breaks).

    AWS SNS rejects `Publish` calls with `InvalidParameterException` if `Subject` contains
    non-ASCII characters (such as em-dash or arrow), control characters/newlines,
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
    "UNKNOWN": "Train status unavailable - verify live updates",
    "WATCH": "Keep an eye on your connection",
    "AT_RISK": "Your connection is at risk",
    "CRITICAL": "Your connection is at high risk",
    "DISRUPTED": "Your journey is disrupted",
    "SAFE": "All clear - your connection looks achievable",
}

CLASSIFICATION_LABELS = {
    "SAFE": "SAFE",
    "WATCH": "WATCH",
    "AT_RISK": "AT RISK",
    "CRITICAL": "CRITICAL",
    "DISRUPTED": "DISRUPTED",
    "UNKNOWN": "STATUS UNCONFIRMED",
}

ASSESSMENT_LABELS = {
    "SAFE": "Your connecting train appears achievable based on current updates.",
    "WATCH": "Your connection is currently achievable, but developing delay or fog reduces your transfer margin.",
    "AT_RISK": "Current delay indicators suggest you may miss your connecting train; review your backup options below.",
    "CRITICAL": "Current delay indicators show a high risk of missing your connecting train; prepare a backup plan now.",
    "DISRUPTED": "A reported cancellation or short-termination affects your planned itinerary.",
    "UNKNOWN": "Live operational status is incomplete; verify both trains on official railway channels.",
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


def _estimate_shifted_hhmm(sched_hhmm: str, delay_min: float) -> Optional[str]:
    """Return estimated `HH:MM` (with ` (+Nd)` rollover) given `HH:MM` and delay in minutes."""
    s = str(sched_hhmm or "").strip()
    if not s or ":" not in s:
        return None
    parts = s.split(":")
    if len(parts) < 2:
        return None
    try:
        hh = int(parts[0])
        mm = int(parts[1][:2])
    except ValueError:
        return None
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        return None
    total = hh * 60 + mm + int(round(delay_min))
    day_off = total // 1440
    mod = total % 1440
    base = f"{mod // 60:02d}:{mod % 60:02d}"
    if day_off > 0:
        return f"{base} (+{day_off}d)"
    return base


def _format_alert_reason(why: str) -> str:
    w = str(why or "").strip()
    if not w:
        return "Scheduled connection risk update."
    mapping = {
        "feed silent - running blind": "Live train updates have been silent for 45+ minutes.",
        "risk increased materially": "Projected connection risk increased significantly since your last advisory.",
        "train operational status unknown - verify live": "Operational status for at least one train is currently unconfirmed.",
        "all clear": "Fresh verified updates indicate your connection is back within a comfortable margin.",
        "status verified - all clear": "Live status is now verified and your connection appears achievable.",
    }
    if w in mapping:
        return mapping[w]
    if w.startswith("escalated to "):
        lvl = w[len("escalated to "):].strip().replace("_", " ")
        return f"Connection risk escalated to {lvl}."
    if w.startswith("disrupted:"):
        return f"Operational disruption reported ({w.split(':', 1)[1].strip().replace('_', ' ')})."
    if w.startswith("disruption cleared"):
        return f"Previous disruption cleared; current status is {w.split('now ', 1)[-1].strip().replace('_', ' ')}."
    if w.startswith("platform changed:"):
        return f"Platform change detected ({w.split(':', 1)[1].strip()})."
    return w


def _format_uncertainty_line(uncertainty_level: Optional[str]) -> str:
    lvl = str(uncertainty_level or "").strip().upper()
    if lvl == "LOW":
        return "High confidence (recent live updates available for both trains)."
    if lvl == "MODERATE":
        return "Moderate uncertainty (some forecast or data limitations apply)."
    if lvl == "HIGH":
        return "High uncertainty (stale updates, conflicting reports, or missing connecting-train data)."
    if lvl == "INSUFFICIENT_DATA":
        return "Insufficient live data (verify train running status officially before acting)."
    return "Standard advisory confidence (verify live updates officially)."


def _format_recommended_action(state: str, stn: str, t2_no: str, has_options: bool) -> str:
    if state == "DISRUPTED":
        return (
            f"Check official railway disruption notices immediately and review alternative onward options from {stn} "
            "before travelling."
        )
    if state == "CRITICAL":
        if has_options:
            return (
                f"Prepare to take an alternative train from {stn} in case Train {t2_no} departs before you arrive. "
                "Review the candidate options below and confirm live status and seats on IRCTC/NTES."
            )
        return (
            f"Prepare a backup travel or stay plan at {stn} in case you miss Train {t2_no}, "
            "and check official IRCTC/NTES schedules for onward departures."
        )
    if state == "AT_RISK":
        return (
            f"Keep a backup plan ready at {stn} and check platform assignments before arrival so you can move directly "
            f"toward Train {t2_no} if it remains reachable."
        )
    if state == "WATCH":
        return (
            f"Continue monitoring updates as you approach {stn} and keep your belongings ready for a prompt transfer "
            f"to Train {t2_no}."
        )
    if state == "SAFE":
        return f"Proceed as planned for your transfer at {stn}, and confirm platform numbers on station boards upon arrival."
    return (
        f"Verify live running status for both trains on NTES/IRCTC before reaching {stn}, "
        "as current automated feed information is incomplete."
    )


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
    """Render a clean, passenger-friendly plain-text SNS advisory `(subject, body)`."""
    head = HEADLINES.get(state, "Connection update")
    leg1 = trip.get("leg1") or {}
    leg2 = trip.get("leg2") or {}
    t1_no = str(leg1.get("train") or "Train 1")
    t1_name = str(leg1.get("trainName") or "").strip()
    t2_no = str(leg2.get("train") or "Train 2")
    t2_name = str(leg2.get("trainName") or "").strip()
    stn = str(trip.get("transferStn") or "Interchange")
    dest = str(trip.get("destStn") or "").strip()
    board = str(leg1.get("boardingStn") or leg1.get("origin") or "").strip()
    j_date = str(leg1.get("date") or "").strip()
    sched_arr = str(leg1.get("schedArr") or "").strip()
    sched_dep = str(leg2.get("schedDep") or "").strip()

    if why.startswith("platform changed:") and platform_changes:
        summary = ", ".join(
            f"Train {pc.get('train', '?')} (PF {pc.get('from', '?')} -> PF {pc.get('to', '?')})"
            for pc in platform_changes
        )
        subject = f"FogMode Advisory: Platform change - {summary}"
    elif state == "DISRUPTED":
        subject = f"FogMode Advisory: {head} (DISRUPTED) - {t1_no} to {t2_no} at {stn}"
    elif p is not None:
        pct = round(p * 100)
        subject = f"FogMode Advisory: {head} ({pct}%) - {t1_no} -> {t2_no} at {stn}"
    else:
        subject = f"FogMode Advisory: {head} - {t1_no} -> {t2_no} at {stn}"

    gap_min = round(float(trip.get("gapMin", 0)))
    mct_min = round(float(trip.get("mctMin", 0)))
    planned_buffer = gap_min - mct_min
    route_parts = [part for part in (board, stn, dest) if part]
    route_str = " -> ".join(route_parts) if route_parts else stn

    if alert_number is not None and max_alerts is not None:
        notif_line = f"Notification {int(alert_number)} of {int(max_alerts)} | Interchange: {stn}"
    elif alert_number is not None:
        notif_line = f"Notification {int(alert_number)} | Interchange: {stn}"
    else:
        notif_line = f"Interchange: {stn}"

    # 1. EMAIL HEADER
    sections: List[str] = [
        "\n".join(
            [
                "FOGMODE",
                "Railway Connection Protection Advisory",
                notif_line,
            ]
        )
    ]

    # 2. JOURNEY OVERVIEW
    t1_label = f"{t1_no} ({t1_name})" if t1_name else t1_no
    t2_label = f"{t2_no} ({t2_name})" if t2_name else t2_no
    overview_lines = ["JOURNEY OVERVIEW"]
    if j_date:
        overview_lines.append(f"Journey Date: {j_date}")
    overview_lines.append(f"Route: {route_str}")
    overview_lines.append(
        f"Feeder Train: {t1_label}" + (f" (Scheduled arrival at {stn}: {sched_arr})" if sched_arr else "")
    )
    overview_lines.append(
        f"Connecting Train: {t2_label}" + (f" (Scheduled departure from {stn}: {sched_dep})" if sched_dep else "")
    )
    overview_lines.append(f"Scheduled Transfer Time: {gap_min} min")
    sections.append("\n".join(overview_lines))

    # 3. CONNECTION RISK ASSESSMENT
    risk_lines = [
        "CONNECTION RISK ASSESSMENT",
        f"Risk Classification: {CLASSIFICATION_LABELS.get(state, state)}",
    ]
    if state == "DISRUPTED":
        risk_lines.append("Risk Score: Not applicable (operational disruption reported)")
        risk_lines.append(
            "Connection Assessment: "
            + DISRUPTION_LABELS.get(
                disruption_reason or "",
                "An operational disruption affects one or more trains on your itinerary.",
            )
        )
    else:
        if p is not None:
            risk_lines.append(
                f"Risk Score: {round(p * 100)}% (uncalibrated heuristic risk indicator, not a verified probability)"
            )
        else:
            risk_lines.append("Risk Score: Unavailable (insufficient live train data)")
        risk_lines.append(f"Connection Assessment: {ASSESSMENT_LABELS.get(state, ASSESSMENT_LABELS['UNKNOWN'])}")
    risk_lines.append(f"Main Reason for Alert: {_format_alert_reason(why)}")
    risk_lines.append(f"Confidence / Uncertainty: {_format_uncertainty_line(uncertainty_level)}")
    sections.append("\n".join(risk_lines))

    # 4. TRAIN STATUS
    status_lines = ["TRAIN STATUS"]
    if state == "DISRUPTED":
        status_lines.append(
            f"Feeder Train ({t1_no}): "
            + (
                DISRUPTION_LABELS.get(disruption_reason or "", "Affected by reported operational disruption.")
                if (disruption_reason or "").startswith(("leg1_", "both_"))
                else (
                    f"Estimated delay ~+{round(mu_feeder)} min."
                    if mu_feeder is not None
                    else "Live delay estimate unavailable."
                )
            )
        )
        status_lines.append(
            f"Connecting Train ({t2_no}): "
            + (
                DISRUPTION_LABELS.get(disruption_reason or "", "Affected by reported operational disruption.")
                if "leg2_" in (disruption_reason or "") or (disruption_reason or "").startswith("both_")
                else (
                    f"Estimated delay ~+{round(mu_conn)} min."
                    if mu_conn is not None and mu_conn > 0
                    else "Live status unconfirmed or running per schedule."
                )
            )
        )
    else:
        if mu_feeder is not None:
            est_arr = _estimate_shifted_hhmm(sched_arr, mu_feeder) if sched_arr else None
            delay_r = round(mu_feeder)
            if delay_r > 0:
                delay_desc = f"projected ~+{delay_r} min late"
            elif delay_r < 0:
                delay_desc = f"projected ~{abs(delay_r)} min early"
            else:
                delay_desc = "projected on time (0 min delay)"
            time_parts = []
            if sched_arr:
                time_parts.append(f"scheduled {sched_arr}")
            if est_arr:
                time_parts.append(f"estimated arrival ~{est_arr}")
            time_suffix = f" ({', '.join(time_parts)})" if time_parts else ""
            status_lines.append(f"Feeder Train ({t1_no}): Live/estimated status {delay_desc} at {stn}{time_suffix}.")
        else:
            sched_note = f" (scheduled {sched_arr})" if sched_arr else ""
            status_lines.append(
                f"Feeder Train ({t1_no}): Live delay estimate is currently unavailable{sched_note}."
            )

        if conditional_on_leg2_schedule or mu_conn is None:
            sched_note2 = f" (scheduled {sched_dep})" if sched_dep else ""
            status_lines.append(
                f"Connecting Train ({t2_no}): Live status is unavailable{sched_note2}; "
                "this assessment is conditional on scheduled departure."
            )
        elif mu_conn > 0:
            est_dep = _estimate_shifted_hhmm(sched_dep, mu_conn) if sched_dep else None
            dep_parts = []
            if sched_dep:
                dep_parts.append(f"scheduled {sched_dep}")
            if est_dep:
                dep_parts.append(f"estimated departure ~{est_dep}")
            dep_suffix = f" ({', '.join(dep_parts)})" if dep_parts else ""
            status_lines.append(
                f"Connecting Train ({t2_no}): Live/estimated delay ~+{round(mu_conn)} min{dep_suffix}, "
                "factored into this assessment."
            )
        else:
            sched_note2 = f" (scheduled {sched_dep})" if sched_dep else ""
            status_lines.append(
                f"Connecting Train ({t2_no}): Confirmed running near schedule{sched_note2} (live delay ~{round(mu_conn)} min)."
            )

    hist = trip.get("historicalContext") or {}
    h1 = hist.get("leg1") if isinstance(hist, dict) else None
    if isinstance(h1, dict) and h1.get("available") and h1.get("medianMin") is not None:
        p90_v = h1.get("p90Min") if h1.get("p90Min") is not None else h1["medianMin"]
        status_lines.append(
            f"Historical Delay Reference (not live): Train {t1_no} ({h1.get('matchLevel', 'route')}, "
            f"n={h1.get('count', '?')}) typically records a median delay of +{round(float(h1['medianMin']))} min "
            f"(90th percentile +{round(float(p90_v))} min)."
        )

    evaluated_at = str(trip.get("evaluatedAt") or "").strip()
    freshness_text = (
        f"Last successful live update {round(stale_min)} min ago"
        if stale_min is not None
        else "Live update age unavailable"
    )
    if evaluated_at:
        freshness_text = f"{freshness_text} (evaluated at {evaluated_at})"
    status_lines.append(f"Data Freshness: {freshness_text}.")

    if platform_changes:
        kind_labels = {
            "observed": "live observation",
            "estimated": "estimated - confirm on station boards",
            "simulated": "simulated",
        }
        for pc in platform_changes:
            k_lbl = kind_labels.get(str(pc.get("kind") or "").lower(), "unverified source")
            status_lines.append(
                f"Platform Update ({k_lbl}): Train {pc.get('train', '?')} at {pc.get('station', stn)} "
                f"changed from PF {pc.get('from', '?')} to PF {pc.get('to', '?')} - verify on station display boards."
            )
    sections.append("\n".join(status_lines))

    # 5. TRANSFER ANALYSIS
    transfer_lines = [
        "TRANSFER ANALYSIS",
        f"Scheduled Transfer Gap: {gap_min} min",
        f"Estimated Walking Time (MCT): {mct_min} min",
        f"Planned Buffer Before Delay: {planned_buffer} min",
    ]
    if state == "DISRUPTED":
        transfer_lines.append(
            "Remaining Transfer Buffer: Not applicable due to reported train cancellation or short-termination."
        )
    elif mu_feeder is not None:
        conn_shift = round(mu_conn) if (mu_conn is not None and not conditional_on_leg2_schedule) else 0
        est_remaining = planned_buffer - round(mu_feeder) + conn_shift
        cond_note = " (assuming connecting train departs on schedule)" if conditional_on_leg2_schedule else ""
        if est_remaining >= 15:
            buf_desc = "comfortable margin for platform transfer"
        elif est_remaining >= 0:
            buf_desc = "tight margin - minimal room for further delay"
        else:
            buf_desc = "at risk - projected arrival leaves less than the estimated walking time"
        transfer_lines.append(f"Estimated Remaining Buffer: {est_remaining} min{cond_note} ({buf_desc}).")
    else:
        transfer_lines.append(
            "Estimated Remaining Buffer: Unavailable until a live feeder train delay update is received."
        )
    sections.append("\n".join(transfer_lines))

    # 6. RECOMMENDED ACTION
    action_lines = [
        "RECOMMENDED ACTION",
        _format_recommended_action(state, stn, t2_no, bool(options)),
    ]
    if state in ("AT_RISK", "CRITICAL", "DISRUPTED"):
        if options:
            action_lines.append(
                f"Candidate onward trains from {stn} (no booking has been made; verify live status and seat availability officially):"
            )
            for idx, o in enumerate(options, start=1):
                tag = "live status verified" if o.get("statusVerified") else "scheduled only, status unverified"
                if o.get("isDemoData"):
                    tag = f"demo timetable, {tag}"
                margin = o.get("marginStatus")
                margin_str = f", {str(margin).lower()} margin" if margin else ""
                dep_date = o.get("estimatedDepartureDate") or o.get("departureDate") or o.get("depDate")
                date_str = f" on {dep_date}" if dep_date else ""
                dep_stn = o.get("station") or stn
                action_lines.append(
                    f"  {idx}. {o['depLabel']}{date_str} from {dep_stn} - {o.get('train', '')} {o['name']} "
                    f"(wait ~{o['waitMin']} min{margin_str}; {tag})"
                )
        elif recommendation_note:
            action_lines.append(recommendation_note)
        action_lines.append(
            f"Waiting & Stay Guidance: If you miss Train {t2_no} or face a long wait at {stn}, "
            "you can check IRCTC Retiring Rooms (https://www.rr.irctc.co.in/home) or nearby lodging locations in the FogMode dashboard "
            "(room availability is not verified)."
        )
    sections.append("\n".join(action_lines))

    # 7. IMPORTANT INFORMATION
    info_lines = ["IMPORTANT INFORMATION"]
    if visibility_m is not None:
        fog_cat = trip.get("effectiveFog", trip.get("fog", "dense"))
        partial_tag = " (partial coverage - do not assume confirmed clear)" if weather_is_partial else ""
        info_lines.append(f"- Route visibility forecast ahead: ~{round(visibility_m)} m ({fog_cat}{partial_tag}).")
    if weather_warning:
        info_lines.append(f"- Weather coverage notice: {weather_warning}")
    if status_unknown or why.startswith("train operational status unknown"):
        info_lines.append(
            "- Operational status for at least one train is currently unknown. "
            "Do not assume the train is running on schedule; verify live status officially."
        )
    if why.startswith("feed silent") or (stale_min is not None and stale_min >= 45.0):
        info_lines.append(
            "- Train updates have been silent for 45+ minutes, so current delay projections carry higher uncertainty."
        )
    if conditional_on_leg2_schedule and state != "DISRUPTED":
        info_lines.append(
            f"- Live feed for connecting train {t2_no} is unavailable; this assessment is conditional on scheduled departure."
        )
    if isinstance(h1, dict) and h1.get("available"):
        info_lines.append(
            "- Historical delay figures are past statistics for context only and do not represent live running delays."
        )
    info_lines.append(
        "- Risk scores are uncalibrated heuristic indicators and must not be interpreted as verified probabilities."
    )
    sections.append("\n".join(info_lines))

    # 8. FOOTER
    sections.append(
        "\n".join(
            [
                "FogMode - Railway Connection Protection Advisory",
                "Advisory only - automated travel advisory.",
                "Information is based on available railway and historical data and may change.",
                "Verify live train status, platform numbers, and seat availability on official railway channels (NTES / IRCTC).",
            ]
        )
    )

    return subject, "\n\n".join(sections)
