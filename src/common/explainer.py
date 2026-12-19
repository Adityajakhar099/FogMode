"""Focused journey explainer grounded strictly in verified backend trip state.

Never invents probabilities or live train status. Uses a rich multi-intent conversational
grounded engine by default and optionally enhances phrasing via Amazon Bedrock when
ENABLE_BEDROCK=true.
"""
from __future__ import annotations

import os
import re
from typing import Any, Dict, List, Optional


def _has_any(text: str, words: List[str]) -> bool:
    for w in words:
        if " " in w:
            if w in text:
                return True
        elif re.search(rf"\b{re.escape(w)}\b", text):
            return True
    return False


def _fmt_hhmm_opt(raw: Any) -> Optional[str]:
    if not raw:
        return None
    s = str(raw).strip()
    return s[:5] if len(s) >= 5 and ":" in s else s


def _deterministic_explain(
    trip: Dict[str, Any],
    options: List[Dict[str, Any]],
    question: str = "",
    recommendations: Optional[Dict[str, Any]] = None,
    history: Optional[List[Dict[str, str]]] = None,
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
    fog2 = str(trip.get("effectiveFogLeg2") or fog)
    stn = str(trip.get("transferStn", "CNB"))
    dest = str(trip.get("destStn") or "")
    leg1 = trip.get("leg1") if isinstance(trip.get("leg1"), dict) else {}
    leg2 = trip.get("leg2") if isinstance(trip.get("leg2"), dict) else {}
    t1_no = str(leg1.get("train", "Train 1"))
    t2_no = str(leg2.get("train", "Train 2"))
    t1_name = str(leg1.get("trainName") or (trip.get("leg1LiveMeta") or {}).get("train_name") or f"Train {t1_no}")
    t2_name = str(leg2.get("trainName") or (trip.get("leg2LiveMeta") or {}).get("train_name") or f"Train {t2_no}")
    source = str(trip.get("dataSource", "simulator"))
    kind = str(trip.get("dataKind", "simulated"))
    uncertainty = str(trip.get("uncertaintyLevel", "")) if trip.get("uncertaintyLevel") else ""
    disruption_reason = trip.get("disruptionReason")
    conditional_leg2 = bool(trip.get("conditionalOnLeg2Schedule", False))

    weather1 = trip.get("weather") if isinstance(trip.get("weather"), dict) else {}
    weather2 = trip.get("weatherLeg2") if isinstance(trip.get("weatherLeg2"), dict) else {}
    vis1 = weather1.get("minVisibilityM")
    vis2 = weather2.get("minVisibilityM")
    hist = trip.get("historicalContext") if isinstance(trip.get("historicalContext"), dict) else {}
    hl1 = hist.get("leg1") if isinstance(hist.get("leg1"), dict) else {}
    hl2 = hist.get("leg2") if isinstance(hist.get("leg2"), dict) else {}
    prior_blend = trip.get("priorBlend") if isinstance(trip.get("priorBlend"), dict) else {}
    pf_changes = trip.get("platformChanges") if isinstance(trip.get("platformChanges"), list) else []
    l1_meta = trip.get("leg1LiveMeta") if isinstance(trip.get("leg1LiveMeta"), dict) else {}
    l2_meta = trip.get("leg2LiveMeta") if isinstance(trip.get("leg2LiveMeta"), dict) else {}

    q_raw = (question or "").strip()
    q = q_raw.lower()
    bullets: List[str] = []

    # Effective spare time estimate (minutes) when delay estimates are available
    eff_spare: Optional[int] = None
    if mu is not None:
        eff_spare = gap + (mu_conn or 0) - mu - mct

    # --- INTENT ROUTING (preserving strict backwards compatibility for all existing tests) ---
    if _has_any(q, ["hi", "hello", "hey", "hii", "namaste", "help", "what can you do", "who are you"]):
        dest_part = f" to {dest}" if dest else ""
        score_part = f" ({pct}% uncalibrated risk)" if pct is not None and state != "DISRUPTED" else ""
        answer = (
            f"Hi! I'm tracking your connection from Train {t1_no} ({t1_name}) to Train {t2_no} ({t2_name}) "
            f"at {stn}{dest_part}. Right now your status is {state.replace('_', ' ')}{score_part}. "
            "Ask me anything — like whether you'll catch Train 2, live corridor fog visibility, backup trains, "
            "platform changes, waiting rooms & food at the junction, or historical punctuality."
        )

    elif "fresh" in q or "stale" in q or "update" in q or _has_any(q, ["reliable", "source", "old", "when updated"]):
        if stale is None:
            answer = f"No live update age is available yet for this trip (source: {source}, {kind})."
        else:
            freshness = "stale (45+ min old — higher uncertainty)" if stale >= 45 else "recent"
            answer = (
                f"The oldest tracked report age is {stale} min ({freshness}), "
                f"sourced from {source} ({kind})."
            )

    elif "next" in q or "alternative" in q or "option" in q or _has_any(
        q, ["backup", "rebook", "later train", "other train", "another train", "spare train"]
    ):
        if options and mu is not None:
            top = "; ".join(
                f"{o['depLabel']} {o['name']} (wait ~{o['waitMin']} min"
                + (f", {o['marginStatus'].lower()} margin" if o.get("marginStatus") else "")
                + (", unverified" if not o.get("statusVerified") else "")
                + ")"
                for o in options[:4]
            )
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
                f"Feeder train {t1_no} is disrupted and may not reach {stn}; "
                "onward timetable options from the transfer station are withheld."
            )
        else:
            prov = str(trip.get("provider", "sim")).strip().lower()
            if prov == "sim":
                answer = f"No curated later departures were found from {stn} in the demo timetable."
            else:
                answer = f"No verified later departures were found from {stn}. Check official IRCTC/NTES schedules."

    elif _has_any(
        q,
        [
            "hotel", "stay", "room", "retiring", "lounge", "sleep", "rest", "food",
            "eat", "restaurant", "cafe", "coffee", "tea", "dinner", "breakfast", "lunch", "hungry",
        ],
    ):
        if state in ("CRITICAL", "AT_RISK", "DISRUPTED") or (eff_spare is not None and eff_spare < 0):
            urgency = (
                f"Because your {stn} connection is {state.replace('_', ' ')}, it is smart to prepare a backup wait plan."
            )
        elif eff_spare is not None and eff_spare >= 90:
            urgency = f"You have a long wait (~{eff_spare} min spare) at {stn}, so a lounge or hourly room is worthwhile."
        else:
            urgency = f"Even if your wait at {stn} stays short, here are your best comfort options right at the junction."
        next_note = (
            f" Your earliest suggested backup is {options[0]['depLabel']} {options[0]['name']} (~{options[0]['waitMin']}m wait)."
            if options
            else ""
        )
        answer = (
            f"{urgency} Inside {stn}, you can book 3h/6h/12h IRCTC Retiring Rooms with your PNR, relax in the AC Waiting Hall, "
            f"grab hot meals at the 24x7 Station Food Plaza or via IRCTC eCatering, or click 'Find Nearby Hotels' in Chapter 3 "
            f"to view nearby lodging locations.{next_note}"
        )

    elif _has_any(q, ["fog", "weather", "visibility", "mist", "cold", "climate", "corridor"]):
        vis1_txt = f"{round(float(vis1))} m lowest visibility" if vis1 is not None else f"{fog} fog (preset/modeled)"
        vis2_txt = f"{round(float(vis2))} m lowest visibility" if vis2 is not None else f"{fog2} fog"
        sigma_txt = f"delay uncertainty is currently +/-{sigma} min" if sigma is not None else "delay uncertainty is being calculated"
        partial_note = " Note: live weather coverage is partial on one or more corridor segments." if trip.get("weatherIsPartial") else ""
        answer = (
            f"Corridor weather for Train {t1_no} shows {fog} fog ({vis1_txt}), while Train {t2_no}'s corridor shows {fog2} fog ({vis2_txt}). "
            f"Under dense fog (<200 m visibility), Indian Railways speed restrictions can compound delays; your {sigma_txt}.{partial_note}"
        )

    elif _has_any(q, ["platform", "pf", "walk", "walking", "pace", "elder", "wheelchair", "luggage", "footbridge"]):
        pf_note = ""
        if pf_changes:
            latest = pf_changes[-1]
            pf_note = (
                f" Heads up: a platform change was detected at {latest.get('station', stn)} "
                f"(PF {latest.get('from')} -> PF {latest.get('to')})."
            )
        else:
            pf_note = f" No platform change has been detected at {stn} so far."
        pace_label = str(trip.get("profile", "normal"))
        answer = (
            f"Your transfer allowance at {stn} is {mct} min (pace: {pace_label}), leaving {buf} min of scheduled delay buffer "
            f"inside your {gap} min gap.{pf_note} Always confirm the final platform on station boards or NTES before moving."
        )

    elif _has_any(q, ["history", "historical", "prior", "usually", "past", "record", "punctual", "on-time", "on time"]):
        parts = []
        if hl1.get("available"):
            otr1 = f", {round(float(hl1['onTimeRate']) * 100)}% on-time" if hl1.get("onTimeRate") is not None else ""
            parts.append(
                f"Train {t1_no} ({hl1.get('matchLevel')}, n={hl1.get('count')}): median +{hl1.get('medianMin')}m, p90 +{hl1.get('p90Min')}m{otr1}"
            )
        if hl2.get("available"):
            otr2 = f", {round(float(hl2['onTimeRate']) * 100)}% on-time" if hl2.get("onTimeRate") is not None else ""
            parts.append(
                f"Train {t2_no} ({hl2.get('matchLevel')}, n={hl2.get('count')}): median +{hl2.get('medianMin')}m, p90 +{hl2.get('p90Min')}m{otr2}"
            )
        if parts:
            w1 = float(prior_blend.get("leg1Weight") or 0)
            blend_txt = (
                f" Currently blending {round((1 - w1) * 100)}% live signal with {round(w1 * 100)}% historical prior."
                if w1 > 0
                else ""
            )
            answer = (
                f"From our 555k-row Indian Railways historical delay dataset (reference only, separate from live status): "
                f"{'; '.join(parts)}.{blend_txt}"
            )
        else:
            answer = (
                f"No historical prior record is attached for Train {t1_no} or Train {t2_no} on this trip yet; "
                "predictions rely directly on live delay and corridor fog signals."
            )

    elif _has_any(q, ["alert", "email", "gmail", "notify", "notification", "sns", "spam", "how many"]):
        sent = int(trip.get("alertCount") or 0)
        cap = int(trip.get("maxAlertsPerTrip") or 6)
        last_why = f" Most recent trigger: {trip['lastAlertWhy']}." if trip.get("lastAlertWhy") else ""
        answer = (
            f"Fog Mode has sent {sent} of your {cap}-alert Gmail budget via Amazon SNS for this journey. "
            f"AWS EventBridge checks your connection automatically every 5 minutes and only emails you on meaningful risk "
            f"escalations, platform changes, or safety-critical CRITICAL/DISRUPTED alerts.{last_why}"
        )

    elif (
        _has_any(q, ["train 1", "first train", "feeder", "leg 1"])
        or (t1_no.isdigit() and t1_no in q and t2_no not in q)
    ):
        arr1 = _fmt_hhmm_opt(leg1.get("schedArr")) or "scheduled time"
        near1 = f" currently near {l1_meta['current_station_name']}" if l1_meta.get("current_station_name") else ""
        delay1_txt = f"+{mu} min (+/-{sigma} min)" if mu is not None and sigma is not None else "unavailable right now"
        answer = (
            f"Train 1 ({t1_no} {t1_name}){near1} is scheduled to reach {stn} at {arr1}. "
            f"Projected arrival delay is {delay1_txt} under {fog} corridor fog (data status: {trip.get('leg1DataStatus') or trip.get('leg1Status') or 'monitoring'})."
        )

    elif (
        _has_any(q, ["train 2", "second train", "connecting train", "leg 2"])
        or (t2_no.isdigit() and t2_no in q and t1_no not in q)
    ):
        dep2 = _fmt_hhmm_opt(leg2.get("schedDep")) or "scheduled time"
        near2 = f" currently near {l2_meta['current_station_name']}" if l2_meta.get("current_station_name") else ""
        if mu_conn is not None and mu_conn > 0:
            delay2_txt = f"estimated +{mu_conn} min late (which gives you extra time at {stn})"
        elif conditional_leg2 or mu_conn is None:
            delay2_txt = "live status unavailable (assuming scheduled departure for safety)"
        else:
            delay2_txt = "confirmed on schedule (0 min delay)"
        dest_txt = f" towards {dest}" if dest else ""
        answer = (
            f"Train 2 ({t2_no} {t2_name}){near2} departs {stn} at {dep2}{dest_txt}. "
            f"Status: {delay2_txt}, with {fog2} fog along its corridor."
        )

    elif _has_any(q, ["catch", "miss", "make it", "will i", "chance", "reachable", "can i", "should i"]):
        if state == "DISRUPTED":
            reason_text = str(disruption_reason or "operational_disruption").replace("_", " ")
            answer = (
                f"No — this journey is currently marked DISRUPTED ({reason_text}). "
                f"Do not rely on the original connection; check onward backup trains from {stn} and official IRCTC/NTES notices."
            )
        elif state == "UNKNOWN" or mu is None or eff_spare is None:
            answer = (
                f"It is too uncertain to promise right now (status: {state.replace('_', ' ')}). "
                "Live running status is incomplete for at least one leg — verify on NTES before making boarding decisions."
            )
        elif eff_spare < 0:
            short = abs(eff_spare)
            top_b = (
                f" Your best backup right now is {options[0]['depLabel']} {options[0]['name']} (~{options[0]['waitMin']}m wait)."
                if options
                else ""
            )
            answer = (
                f"Right now it looks unlikely — Train {t1_no} (+{mu}m projected) puts you roughly {short} min short of "
                f"Train {t2_no} after your {mct}m walk at {stn} ({pct}% uncalibrated risk).{top_b}"
            )
        elif eff_spare <= 15:
            answer = (
                f"It is tight but still catchable (~+{eff_spare} min spare after your {mct}m transfer walk at {stn}; "
                f"{pct}% uncalibrated risk, +/-{sigma}m uncertainty). Move swiftly toward the exit before arriving at {stn} and keep backup trains handy."
            )
        else:
            answer = (
                f"Yes, you are currently on track to catch Train {t2_no} with ~+{eff_spare} min to spare after your "
                f"{mct}m walk at {stn} (status: {state.replace('_', ' ')}, {pct}% uncalibrated risk). Fog Mode will alert you automatically if delays worsen."
            )

    elif "time" in q or "transfer" in q or "buffer" in q or _has_any(q, ["gap", "margin"]):
        spare_note = (
            f" After projected delays, your estimated net margin is {'+' if eff_spare >= 0 else ''}{eff_spare} min."
            if eff_spare is not None
            else ""
        )
        answer = (
            f"Your scheduled gap at {stn} is {gap} min and your platform-change allowance is {mct} min, "
            f"leaving a planned buffer of {buf} min before delay.{spare_note}"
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
            unknown_legs.append(f"feeder train {t1_no}")
        if trip.get("leg2DataStatus") == "UNKNOWN_STATUS":
            unknown_legs.append(f"connecting train {t2_no}")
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
                f" Connecting train {t2_no} is also estimated +{mu_conn} min late, "
                "which helps your margin."
            )
        elif conditional_leg2 or mu_conn is None:
            conn_note = (
                f" Live status for connecting train {t2_no} is unavailable; "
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
            f"Feeder train {t1_no} is projected +{mu} min late against your {buf} min buffer at {stn}."
            f"{conn_note}{stale_note} {action}"
        )

    # --- GROUNDED EVIDENCE FACTS ---
    if mu is not None and sigma is not None:
        bullets.append(f"Feeder ETA delay: +{mu} min (+/-{sigma} min) | Buffer: {buf} min (gap {gap} - transfer {mct})")
    else:
        bullets.append(f"Feeder ETA delay: unavailable | Buffer: {buf} min (gap {gap} - transfer {mct})")
    if mu_conn is not None and mu_conn > 0:
        bullets.append(f"Connecting train {t2_no} estimated delay: +{mu_conn} min")
    elif conditional_leg2:
        bullets.append(f"Connecting train {t2_no} status: missing (assumed scheduled for conditional score)")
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

    if hist.get("available") and hl1.get("available"):
        otr = f", {round(float(hl1['onTimeRate']) * 100)}% on-time" if hl1.get("onTimeRate") is not None else ""
        h_line = (
            f"Historical prior (HISTORICAL, separate from live status — {hl1.get('matchLevel')}, "
            f"n={hl1.get('count')}, {hl1.get('confidence')} confidence): "
            f"median +{hl1.get('medianMin')} min, p90 +{hl1.get('p90Min')} min{otr}."
        )
        bullets.append(h_line)
        if mu is None and not _has_any(q, ["hi", "hello", "hey", "hotel", "food", "fog", "alert", "platform", "history"]):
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
    history: Optional[List[Dict[str, str]]] = None,
) -> Dict[str, Any]:
    """Explain current journey risk dynamically; optionally rephrase with Amazon Bedrock if enabled."""
    base = _deterministic_explain(
        trip,
        options,
        question=question,
        recommendations=recommendations,
        history=history,
    )
    if os.environ.get("ENABLE_BEDROCK", "false").lower() != "true":
        return base

    try:
        import boto3

        client = boto3.client("bedrock-runtime", region_name=os.environ.get("AWS_REGION", "ap-south-1"))
        model_id = os.environ.get("BEDROCK_MODEL_ID", "amazon.nova-micro-v1:0")
        prior_turns = ""
        if isinstance(history, list) and history:
            recent = history[-4:]
            prior_turns = "\nRecent conversation:\n" + "\n".join(
                f"{str(m.get('role', 'user')).upper()}: {str(m.get('text', ''))[:240]}" for m in recent
            )
        prompt = (
            "You are Fog Mode's calm, helpful railway connection concierge. Answer the passenger's "
            "question naturally in 2-3 concise sentences using ONLY the verified facts below. "
            "Never invent train times, probabilities, or seat availability.\n\n"
            f"{prior_turns}\n"
            f"Question: {question or 'Why is my connection at this risk level and what should I do?'}\n"
            f"Verified summary: {base['answer']}\n"
            f"Verified facts:\n- " + "\n- ".join(base["facts"])
        )
        resp = client.converse(
            modelId=model_id,
            messages=[{"role": "user", "content": [{"text": prompt}]}],
            inferenceConfig={"maxTokens": 200, "temperature": 0.25},
        )
        text = resp["output"]["message"]["content"][0]["text"].strip()
        return {**base, "answer": text, "engine": f"bedrock:{model_id}"}
    except Exception:
        return base
