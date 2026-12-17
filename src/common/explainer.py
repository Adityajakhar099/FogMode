"""Focused journey explainer grounded strictly in verified backend trip state.

Never invents probabilities or live train status. Uses a deterministic explanation
by default and optionally enhances phrasing via Amazon Bedrock when ENABLE_BEDROCK=true.
"""
from __future__ import annotations

import os
from typing import Any, Dict, List


def _deterministic_explain(
    trip: Dict[str, Any],
    options: List[Dict[str, Any]],
    question: str = "",
) -> Dict[str, Any]:
    state = str(trip.get("state", "SAFE"))
    pct = round(float(trip.get("lastP", 0.0)) * 100)
    mu = round(float(trip.get("mu", 0.0)))
    sigma = round(float(trip.get("sigma", 0.0)))
    mu_conn = round(float(trip.get("muConn", 0.0)))
    gap = round(float(trip.get("gapMin", 45)))
    mct = round(float(trip.get("mctMin", 20)))
    buf = gap - mct
    stale = round(float(trip.get("staleMin", 0)))
    fog = str(trip.get("effectiveFog", trip.get("fog", "dense")))
    stn = str(trip.get("transferStn", "CNB"))
    source = str(trip.get("dataSource", "simulator"))
    kind = str(trip.get("dataKind", "simulated"))

    q = (question or "").lower()
    bullets: List[str] = []

    if "fresh" in q or "stale" in q or "update" in q:
        freshness = "stale (45+ min old — higher uncertainty)" if stale >= 45 else "recent"
        answer = (
            f"The latest report for train {trip['leg1']['train']} is {stale} min old ({freshness}), "
            f"sourced from {source} ({kind})."
        )
    elif "next" in q or "alternative" in q or "option" in q:
        if options:
            top = "; ".join(f"{o['depLabel']} {o['name']} (wait ~{o['waitMin']} min)" for o in options[:3])
            answer = (
                f"Using a cautious arrival estimate (expected +{mu} min plus uncertainty margin), "
                f"the next catchable services from {stn} are: {top}. "
                "Verify seat availability on official booking channels."
            )
        else:
            answer = f"No curated later departures were found from {stn} in the demo timetable."
    elif "time" in q or "transfer" in q or "buffer" in q:
        answer = (
            f"Your scheduled gap at {stn} is {gap} min and your platform-change allowance is {mct} min, "
            f"leaving a planned buffer of {buf} min before delay."
        )
    else:
        conn_note = (
            f" Connecting train {trip['leg2']['train']} is also estimated +{mu_conn} min late, which helps your margin."
            if mu_conn > 0
            else ""
        )
        stale_note = (
            f" Because updates have been silent for {stale} min, uncertainty has widened to +/-{sigma} min."
            if stale >= 30
            else f" Current uncertainty is +/-{sigma} min under {fog} fog conditions."
        )
        action = {
            "SAFE": "No action needed right now; Fog Mode continues monitoring automatically.",
            "WATCH": "Keep an eye on updates and review backup options just in case.",
            "AT_RISK": "Review the next connecting services now and prepare a backup plan.",
            "CRITICAL": "Plan to take one of the next connecting services below and check official availability.",
        }.get(state, "Continue monitoring updates.")
        answer = (
            f"Status is {state.replace('_', ' ')} ({pct}% missed-connection probability). "
            f"Feeder train {trip['leg1']['train']} is projected +{mu} min late against your {buf} min buffer at {stn}."
            f"{conn_note}{stale_note} {action}"
        )

    bullets.append(f"Feeder ETA delay: +{mu} min (+/-{sigma} min) | Buffer: {buf} min (gap {gap} - transfer {mct})")
    if mu_conn > 0:
        bullets.append(f"Connecting train {trip['leg2']['train']} estimated delay: +{mu_conn} min")
    bullets.append(f"Fog level: {fog} | Data age: {stale} min | Provenance: {source} ({kind})")
    if trip.get("lastAlertWhy"):
        bullets.append(f"Latest alert trigger: {trip['lastAlertWhy']}")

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
) -> Dict[str, Any]:
    """Explain current journey risk; optionally rephrase with Amazon Bedrock if enabled."""
    base = _deterministic_explain(trip, options, question=question)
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
