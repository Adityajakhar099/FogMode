"""Focused journey explainer grounded strictly in verified backend trip state.

Never invents probabilities or live train status. Uses a deterministic explanation
by default and optionally enhances phrasing via Amazon Bedrock when ENABLE_BEDROCK=true.
"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Optional


def _deterministic_explain(
    trip: Dict[str, Any],
    options: List[Dict[str, Any]],
    question: str = "",
    recommendations: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    state = str(trip.get("state", "SAFE"))
    raw_p = trip.get("riskScore", trip.get("lastP"))
    pct = round(float(raw_p) * 100) if raw_p is not None else None
    raw_mu = trip.get("mu")
    raw_sigma = trip.get("sigma")
    raw_mu_conn = trip.get("muConn")
    raw_stale = trip.get("staleMin")
    mu = round(float(raw_mu)) if raw_mu is not None else None
    sigma = round(float(raw_sigma)) if raw_sigma is not None else None
    mu_conn = round(float(raw_mu_conn)) if raw_mu_conn is not None else None
    gap = round(float(trip.get("gapMin", 45)))
    mct = round(float(trip.get("mctMin", 20)))
    buf = gap - mct
    stale = round(float(raw_stale)) if raw_stale is not None else None
    fog = str(trip.get("effectiveFog", trip.get("fog", "dense")))
    stn = str(trip.get("transferStn", "CNB"))
    source = str(trip.get("dataSource", "simulator"))
    kind = str(trip.get("dataKind", "simulated"))
    uncertainty = str(trip.get("uncertaintyLevel", "")) if trip.get("uncertaintyLevel") else ""
    disruption_reason = trip.get("disruptionReason")
    conditional_leg2 = bool(trip.get("conditionalOnLeg2Schedule", False))

    q = (question or "").lower()
    bullets: List[str] = []

    if "fresh" in q or "stale" in q or "update" in q:
        if stale is None:
            answer = f"No live update age is available yet for this trip (source: {source}, {kind})."
        else:
            freshness = "stale (45+ min old — higher uncertainty)" if stale >= 45 else "recent"
            answer = (
                f"The oldest tracked report age is {stale} min ({freshness}), "
                f"sourced from {source} ({kind})."
            )
    elif "next" in q or "alternative" in q or "option" in q:
        if options and mu is not None:
            top = "; ".join(
                f"{o['depLabel']} {o['name']} (wait ~{o['waitMin']} min"
                + (f", {o['marginStatus'].lower()} margin" if o.get("marginStatus") else "")
                + (", unverified" if not o.get("statusVerified") else "")
                + ")"
                for o in options[:3]
            )
            dest = trip.get("destStn")
            dest_label = f" towards {dest}" if dest else ""
            answer = (
                f"Using a cautious arrival estimate (expected +{mu} min plus uncertainty margin), "
                f"candidate onward services from {stn}{dest_label} are: {top}. "
                "Verify live running status and seat availability on official booking channels."
            )
        elif recommendations and recommendations.get("explanation"):
            answer = str(recommendations["explanation"])
        elif trip.get("leg1DataStatus") == "DISRUPTED":
            answer = (
                f"Feeder train {trip['leg1']['train']} is disrupted and may not reach {stn}; "
                "onward timetable options from the transfer station are withheld."
            )
        else:
            prov = str(trip.get("provider", "sim")).strip().lower()
            if prov == "sim":
                answer = f"No curated later departures were found from {stn} in the demo timetable."
            else:
                answer = f"No verified later departures were found from {stn}. Check official IRCTC/NTES schedules."
    elif "time" in q or "transfer" in q or "buffer" in q:
        answer = (
            f"Your scheduled gap at {stn} is {gap} min and your platform-change allowance is {mct} min, "
            f"leaving a planned buffer of {buf} min before delay."
        )
    elif state == "DISRUPTED":
        reason_text = str(disruption_reason or "operational_disruption").replace("_", " ")
        answer = (
            f"Status is DISRUPTED ({reason_text}). "
            "This is a confirmed operational disruption rather than a routine delay estimate. "
            "Verify rebooking options on official railway channels."
        )
    elif state == "UNKNOWN" or mu is None or sigma is None or pct is None:
        reasons = trip.get("uncertaintyReasons") or []
        unknown_legs = []
        if trip.get("leg1DataStatus") == "UNKNOWN_STATUS":
            unknown_legs.append(f"feeder train {trip['leg1']['train']}")
        if trip.get("leg2DataStatus") == "UNKNOWN_STATUS":
            unknown_legs.append(f"connecting train {trip['leg2']['train']}")
        if unknown_legs:
            answer = (
                f"Status is {state.replace('_', ' ')}: operational status for {' and '.join(unknown_legs)} is unknown. "
                "Do not assume the connection is safe — verify live status on official railway channels."
            )
        elif reasons:
            answer = (
                f"Status is {state.replace('_', ' ')} because required live data is incomplete "
                f"({', '.join(r.replace('_', ' ') for r in reasons)}). "
                "Fog Mode will not report SAFE until both trains have fresh, confirmed status."
            )
        else:
            answer = (
                f"Status is {state.replace('_', ' ')} with insufficient data to compute a delay-based risk score. "
                "Verify live running status on official railway channels."
            )
    else:
        if mu_conn is not None and mu_conn > 0:
            conn_note = (
                f" Connecting train {trip['leg2']['train']} is also estimated +{mu_conn} min late, "
                "which helps your margin."
            )
        elif conditional_leg2 or mu_conn is None:
            conn_note = (
                f" Live status for connecting train {trip['leg2']['train']} is unavailable; "
                "this score is conditional on scheduled departure."
            )
        else:
            conn_note = ""
        stale_note = (
            f" Because updates have been silent for {stale} min, delay uncertainty has widened to +/-{sigma} min."
            if stale is not None and stale >= 30
            else f" Current delay uncertainty is +/-{sigma} min under {fog} fog conditions."
        )
        action = {
            "SAFE": "No action needed right now; Fog Mode continues monitoring automatically.",
            "WATCH": "Keep an eye on updates and review backup options just in case.",
            "AT_RISK": "Review the next connecting services now and prepare a backup plan.",
            "CRITICAL": "Plan to take one of the next connecting services below and check official availability.",
        }.get(state, "Continue monitoring updates.")
        answer = (
            f"Status is {state.replace('_', ' ')} (uncalibrated risk score {pct}%). "
            f"Feeder train {trip['leg1']['train']} is projected +{mu} min late against your {buf} min buffer at {stn}."
            f"{conn_note}{stale_note} {action}"
        )

    if mu is not None and sigma is not None:
        bullets.append(f"Feeder ETA delay: +{mu} min (+/-{sigma} min) | Buffer: {buf} min (gap {gap} - transfer {mct})")
    else:
        bullets.append(f"Feeder ETA delay: unavailable | Buffer: {buf} min (gap {gap} - transfer {mct})")
    if mu_conn is not None and mu_conn > 0:
        bullets.append(f"Connecting train {trip['leg2']['train']} estimated delay: +{mu_conn} min")
    elif conditional_leg2:
        bullets.append(f"Connecting train {trip['leg2']['train']} status: missing (assumed scheduled for conditional score)")
    age_label = f"{stale} min" if stale is not None else "unavailable"
    weather_note = " (partial/incomplete live coverage)" if trip.get("weatherIsPartial") else ""
    bullets.append(f"Fog level: {fog}{weather_note} | Data age: {age_label} | Provenance: {source} ({kind})")
    if trip.get("weatherCoverageWarning"):
        bullets.append(f"Weather coverage: {trip['weatherCoverageWarning']}")
    leg2_wx_warn = trip.get("weatherLeg2CoverageWarning")
    if leg2_wx_warn and leg2_wx_warn != trip.get("weatherCoverageWarning"):
        bullets.append(f"Connecting-train weather coverage: {leg2_wx_warn}")
    if uncertainty:
        bullets.append(f"Uncertainty level: {uncertainty}")
    if trip.get("lastAlertWhy"):
        bullets.append(f"Latest alert trigger: {trip['lastAlertWhy']}")

    hist = trip.get("historicalContext")
    if isinstance(hist, dict) and hist.get("available"):
        hl1 = hist.get("leg1") if isinstance(hist.get("leg1"), dict) else {}
        if hl1.get("available"):
            otr = f", {round(float(hl1['onTimeRate']) * 100)}% on-time" if hl1.get("onTimeRate") is not None else ""
            h_line = (
                f"Historical prior (HISTORICAL, separate from live status — {hl1.get('matchLevel')}, "
                f"n={hl1.get('count')}, {hl1.get('confidence')} confidence): "
                f"median +{hl1.get('medianMin')} min, p90 +{hl1.get('p90Min')} min{otr}."
            )
            bullets.append(h_line)
            if mu is None:
                answer = f"{answer} For reference only (not live): {h_line}"

    return {
        "answer": answer,
        "facts": bullets,
        "engine": "deterministic-grounded",
        "disclaimer": "Explanation is strictly grounded in Fog Mode backend calculations. Verify live status officially.",
    }


def explain_trip(
    trip: Dict[str, Any],
    options: List[Dict[str, Any]],
    question: str = "",
    recommendations: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Explain current journey risk; optionally rephrase with Amazon Bedrock if enabled."""
    base = _deterministic_explain(trip, options, question=question, recommendations=recommendations)
    if os.environ.get("ENABLE_BEDROCK", "false").lower() != "true":
        return base

    try:
        import boto3

        client = boto3.client("bedrock-runtime", region_name=os.environ.get("AWS_REGION", "ap-south-1"))
        model_id = os.environ.get("BEDROCK_MODEL_ID", "amazon.nova-micro-v1:0")
        prompt = (
            "You are Fog Mode's calm railway connection assistant. Answer the passenger's question "
            "in 2-3 concise sentences using ONLY the verified facts below. Never invent train times, "
            "probabilities, or seat availability.\n\n"
            f"Question: {question or 'Why is my connection at this risk level and what should I do?'}\n"
            f"Verified summary: {base['answer']}\n"
            f"Verified facts:\n- " + "\n- ".join(base["facts"])
        )
        resp = client.converse(
            modelId=model_id,
            messages=[{"role": "user", "content": [{"text": prompt}]}],
            inferenceConfig={"maxTokens": 180, "temperature": 0.2},
        )
        text = resp["output"]["message"]["content"][0]["text"].strip()
        return {**base, "answer": text, "engine": f"bedrock:{model_id}"}
    except Exception:
        return base
