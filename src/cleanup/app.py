"""DynamoDB Stream consumer that prunes SNS FilterPolicy entries for expired/removed trips.

Triggered on `REMOVE` events from `TripsTable` (including asynchronous DynamoDB TTL
deletions when a user does not explicitly call `DELETE /trips/{id}`).
- Removes ONLY the expired `tripId` via `remove_trip_from_email_subscription`.
- Never disrupts other active trip subscriptions for the same email.
- Idempotent on repeated/replayed stream events.
- Uses partial batch failure reporting (`batchItemFailures`) so transient SNS errors
  retry only the failed record without blocking the rest of the batch.
- Never logs raw passenger email addresses.
"""
from __future__ import annotations

import os
from typing import Any, Dict, List

import boto3

from common.observability import emit_metrics, extract_request_id, log_event
from common.sns_filters import remove_trip_from_email_subscription

RATE_LIMIT_PREFIX = "RATELIMIT#"

sns = boto3.client("sns")
TOPIC = os.environ["ALERT_TOPIC_ARN"]


def _attr_str(image: Dict[str, Any], key: str) -> str:
    val = image.get(key)
    if isinstance(val, dict) and "S" in val and val["S"] is not None:
        return str(val["S"]).strip()
    return ""


def handler(event: Dict[str, Any], context: Any) -> Dict[str, Any]:
    req_id = extract_request_id(event, context)
    failures: List[Dict[str, str]] = []
    for record in event.get("Records") or []:
        if not isinstance(record, dict) or record.get("eventName") != "REMOVE":
            continue
        ddb = record.get("dynamodb") or {}
        seq = str(ddb.get("SequenceNumber") or "")
        old_image = ddb.get("OldImage") or {}
        if not isinstance(old_image, dict):
            continue

        trip_id = _attr_str(old_image, "tripId")
        record_kind = _attr_str(old_image, "recordKind")
        if not trip_id or trip_id.startswith(RATE_LIMIT_PREFIX) or record_kind == "rate_limit":
            continue

        email = _attr_str(old_image, "email")
        if not email:
            continue

        status = remove_trip_from_email_subscription(sns, TOPIC, email, trip_id)
        is_err = status == "error"
        log_event(
            severity="ERROR" if is_err else "INFO",
            service="fogmode-cleanup",
            operation="sns_cleanup",
            request_id=req_id,
            outcome="failure" if is_err else "success",
            error_category="sns_error" if is_err else None,
            fields={"msg": "sns_cleanup", "tripId": trip_id, "status": status},
        )
        if is_err:
            emit_metrics({"SnsCleanupFailure": 1}, dimensions={"Service": "fogmode-cleanup"})
            if seq:
                failures.append({"itemIdentifier": seq})
            else:
                raise RuntimeError(f"SNS FilterPolicy cleanup failed for trip {trip_id}")

    return {"batchItemFailures": failures}
