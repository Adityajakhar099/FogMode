"""Calm, structured passenger-facing alert templates."""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

HEADLINES = {
    "WATCH": "Keep an eye on your connection",
    "AT_RISK": "Your connection is at risk",
    "CRITICAL": "You will very likely miss your connection",
    "SAFE": "All clear — your connection looks achievable",
}


def render_alert(
    trip: Dict[str, Any],
    state: str,
    p: float,
    why: str,
    mu_feeder: float,
    stale_min: float,
    options: List[Dict[str, Any]],
    mu_conn: Optional[float] = None,
    visibility_m: Optional[float] = None,
) -> Tuple[str, str]:
    pct = round(p * 100)
    head = HEADLINES.get(state, "Connection update")
    subject = f"Fog Mode: {head} ({pct}%)"

    buffer_min = round(float(trip["gapMin"]) - float(trip["mctMin"]))
    lines = [
        f"{head} ({pct}% chance of missing).",
        (
            f"Feeder train {trip['leg1']['train']} is expected ~{round(mu_feeder)} min late "
            f"at {trip['transferStn']}; your planned buffer is ~{buffer_min} min. "
            f"(Last update {round(stale_min)} min ago.)"
        ),
    ]
    if mu_conn is not None and mu_conn > 0:
        lines.append(
            f"Connecting train {trip['leg2']['train']} is also estimated ~{round(mu_conn)} min late, "
            "which is factored into this probability."
        )
    if visibility_m is not None:
        lines.append(f"Route forecast visibility ahead: ~{round(visibility_m)} m ({trip.get('fog', 'dense')} fog).")
    if why.startswith("feed silent"):
        lines.append("Train updates have been silent for 45+ minutes, so this estimate is less certain.")
    if state in ("AT_RISK", "CRITICAL") and options:
        summary = "; ".join(
            f"{o['depLabel']} {o['name']} (wait {o['waitMin']} min)" for o in options
        )
        lines.append(f"Next options from {trip['transferStn']}: {summary}")
    lines.append("Advisory only — verify live status and seat availability on official railway channels.")
    return subject, "\n".join(lines)
