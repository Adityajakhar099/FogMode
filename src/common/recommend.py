"""Next-services recommender for alternative connecting trains."""
from __future__ import annotations

import csv
from pathlib import Path
from typing import Any, Dict, List, Optional

TIMETABLE_CSV = Path(__file__).resolve().parents[1] / "data" / "timetable_demo.csv"


def _fmt_time(min_of_day: int) -> str:
    m = int(min_of_day) % 1440
    return f"{m // 60:02d}:{m % 60:02d}"


def next_services_from_csv(
    station: str,
    eta_min_of_day: float,
    mct_min: float,
    exclude_train: Optional[str] = None,
    k: int = 3,
) -> List[Dict[str, Any]]:
    """Local CSV fallback (used in tests and if DynamoDB timetable is empty)."""
    earliest = int(eta_min_of_day + mct_min)
    matches = []
    if not TIMETABLE_CSV.exists():
        return []
    with TIMETABLE_CSV.open("r", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            if row["station"] != station:
                continue
            dep = int(row["depMin"])
            if dep < earliest:
                continue
            if exclude_train and row["train"] == exclude_train:
                continue
            matches.append(
                {
                    "train": row["train"],
                    "name": row["name"],
                    "destination": row["destination"],
                    "depMin": dep,
                    "depLabel": _fmt_time(dep),
                    "waitMin": max(0, dep - int(eta_min_of_day)),
                    "source": "curated-timetable",
                    "kind": "timetable",
                }
            )
    matches.sort(key=lambda x: x["depMin"])
    return matches[:k]


def next_services(
    table: Any,
    station: str,
    eta_min_of_day: float,
    mct_min: float,
    exclude_train: Optional[str] = None,
    k: int = 3,
) -> List[Dict[str, Any]]:
    """Query DynamoDB FogTimetable for next k catchable departures after ETA + MCT."""
    from boto3.dynamodb.conditions import Key

    earliest = int(eta_min_of_day + mct_min)
    try:
        rows = table.query(
            KeyConditionExpression=Key("station").eq(station) & Key("depKey").gte(f"{earliest:04d}"),
            Limit=25,
        ).get("Items", [])
    except Exception:
        rows = []

    if not rows:
        return next_services_from_csv(station, eta_min_of_day, mct_min, exclude_train=exclude_train, k=k)

    out = []
    for r in rows:
        if exclude_train and r["train"] == exclude_train:
            continue
        dep = int(r["depMin"])
        out.append(
            {
                "train": r["train"],
                "name": r["name"],
                "destination": r.get("destination", ""),
                "depMin": dep,
                "depLabel": _fmt_time(dep),
                "waitMin": max(0, dep - int(eta_min_of_day)),
                "source": "dynamodb-timetable",
                "kind": "timetable",
            }
        )
        if len(out) >= k:
            break
    return out
