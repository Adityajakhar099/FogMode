"""Shared Amazon SNS email subscription FilterPolicy helpers.

All passengers share one `AlertTopic` partitioned by `MessageAttributes.tripId`.
To prevent cross-user alert leakage and SNS `InvalidParameterException` on empty
match lists:
- Never write `FilterPolicy: {}` (that removes filtering and broadcasts all alerts).
- Never write `FilterPolicy: {"tripId": []}` (rejected by Amazon SNS).
- When the last trip is removed from a confirmed subscription, write
  `{"tripId": ["__none__"]}`, a sentinel that cannot match any UUID `tripId`.
"""
from __future__ import annotations

import json
from typing import Any, Callable, List, Optional

from botocore.exceptions import ClientError

from common.observability import log_event

EMPTY_FILTER_SENTINEL = "__none__"


def _parse_filter_ids(raw_policy: str | None) -> List[str]:
    try:
        policy = json.loads(raw_policy or "{}")
    except (ValueError, TypeError):
        return []
    raw_ids = policy.get("tripId", []) if isinstance(policy, dict) else []
    if not isinstance(raw_ids, list):
        return []
    return [str(x) for x in raw_ids if str(x) and str(x) != EMPTY_FILTER_SENTINEL]


def ensure_email_subscription(
    sns_client: Any,
    topic_arn: str,
    email: str,
    trip_id: str,
    max_trips: int,
    is_active_fn: Optional[Callable[[str], bool]] = None,
    allow_subscribe: bool = True,
) -> str:
    """Subscribe `email` or append `trip_id` to an existing confirmed subscription's FilterPolicy.

    If `max_trips` is reached and `is_active_fn` is provided, stale/ended trip IDs
    are pruned from the FilterPolicy first so old journeys never silently block
    alerts for new trips. Pass `allow_subscribe=False` when reconciling an already-
    confirmed subscription from a caller without `sns:Subscribe` permission (e.g. Evaluator).
    """
    target = str(email or "").strip().lower()
    if not target:
        return "none"
    cap = max(1, int(max_trips))
    try:
        paginator = sns_client.get_paginator("list_subscriptions_by_topic")
        for page in paginator.paginate(TopicArn=topic_arn):
            for sub in page.get("Subscriptions", []):
                if sub.get("Protocol") == "email" and sub.get("Endpoint", "").lower() == target:
                    arn = sub.get("SubscriptionArn", "")
                    if arn.startswith("arn:aws:sns:"):
                        attrs = sns_client.get_subscription_attributes(SubscriptionArn=arn).get("Attributes", {})
                        ids = _parse_filter_ids(attrs.get("FilterPolicy"))
                        if trip_id not in ids:
                            if len(ids) >= cap and is_active_fn is not None:
                                ids = [tid for tid in ids if is_active_fn(tid)]
                            if len(ids) >= cap:
                                log_event(
                                    severity="WARN",
                                    service="fogmode-common",
                                    operation="sns_ensure_subscription",
                                    outcome="limit_reached",
                                    fields={"tripId": trip_id, "cap": cap},
                                )
                                return "limit_reached"
                            ids = ids + [trip_id]
                            sns_client.set_subscription_attributes(
                                SubscriptionArn=arn,
                                AttributeName="FilterPolicy",
                                AttributeValue=json.dumps({"tripId": ids}),
                            )
                        return "active"
                    log_event(
                        severity="INFO",
                        service="fogmode-common",
                        operation="sns_ensure_subscription",
                        outcome="pending_confirmation",
                        fields={"tripId": trip_id},
                    )
                    return "pending_confirmation"
        if not allow_subscribe:
            return "not_found"
        sns_client.subscribe(
            TopicArn=topic_arn,
            Protocol="email",
            Endpoint=email.strip(),
            Attributes={"FilterPolicy": json.dumps({"tripId": [trip_id]})},
        )
        log_event(
            severity="INFO",
            service="fogmode-common",
            operation="sns_ensure_subscription",
            outcome="subscribed_pending",
            fields={"tripId": trip_id},
        )
        return "pending_confirmation"
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "ClientError")
        log_event(
            severity="ERROR",
            service="fogmode-common",
            operation="sns_ensure_subscription",
            outcome="failure",
            error_category="sns_error",
            fields={"tripId": trip_id, "errorCode": code},
        )
        return "error"


def remove_trip_from_email_subscription(
    sns_client: Any,
    topic_arn: str,
    email: str,
    trip_id: str,
) -> str:
    """Remove `trip_id` from a confirmed email subscription's FilterPolicy.

    Leaves all other active `tripId` values intact. If no trips remain, writes
    `{"tripId": ["__none__"]}` so the subscription stays quiet without forcing
    re-confirmation or broadcasting other users' alerts.
    """
    target = str(email or "").strip().lower()
    if not target or not trip_id:
        return "none"
    try:
        paginator = sns_client.get_paginator("list_subscriptions_by_topic")
        for page in paginator.paginate(TopicArn=topic_arn):
            for sub in page.get("Subscriptions", []):
                if sub.get("Protocol") == "email" and sub.get("Endpoint", "").lower() == target:
                    arn = sub.get("SubscriptionArn", "")
                    if not arn.startswith("arn:aws:sns:"):
                        return "pending_confirmation"
                    attrs = sns_client.get_subscription_attributes(SubscriptionArn=arn).get("Attributes", {})
                    ids = _parse_filter_ids(attrs.get("FilterPolicy"))
                    if trip_id not in ids:
                        return "not_present"
                    remaining = [x for x in ids if x != trip_id]
                    new_policy = {"tripId": remaining if remaining else [EMPTY_FILTER_SENTINEL]}
                    sns_client.set_subscription_attributes(
                        SubscriptionArn=arn,
                        AttributeName="FilterPolicy",
                        AttributeValue=json.dumps(new_policy),
                    )
                    return "removed"
        return "not_found"
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "ClientError")
        log_event(
            severity="ERROR",
            service="fogmode-common",
            operation="sns_remove_subscription",
            outcome="failure",
            error_category="sns_error",
            fields={"tripId": trip_id, "errorCode": code},
        )
        return "error"
