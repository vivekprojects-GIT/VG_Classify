"""Path B dispatch — hand the reward to the rewards Lambda via SQS.

In Lambda, an in-process thread pool is the wrong tool (containers freeze
between invocations; a thread submitted just before the response returns may
never run). So: one SendMessage per feedback-bearing turn; the rewards/ app
consumes the queue with retries + DLQ.

Fallback: when APE_REWARD_SQS_URL is unset (local dev, or before Ticket 7
provisions the queue), the reward applies INLINE on the request path — a few
extra DynamoDB-milliseconds, identical learning result. The system is fully
functional either way; the env var is the only switch.
"""
from __future__ import annotations

import json
from typing import Any, Dict, Optional

import boto3

from log import get_logger, request_id_var
from metrics import emit
from settings import get_settings
from store.dynamo import DynamoStore
from services.reward_apply import apply_reward

log = get_logger(__name__)

_sqs = None


def _sqs_client():
    global _sqs
    if _sqs is None:
        s = get_settings()
        _sqs = boto3.client("sqs", **({"region_name": s.region} if s.region else {}))
    return _sqs


def dispatch_reward(
    store: DynamoStore,
    response_id: str,
    user_id_hash: str,
    signal: str,
    reward: Optional[float],
) -> None:
    """Send to SQS if configured; otherwise apply inline. Never raises into
    the /turn path — a failed dispatch loses one data point, not the turn."""
    queue_url = get_settings().reward_queue_url
    body: Dict[str, Any] = {
        "response_id":  response_id,
        "user_id_hash": user_id_hash,
        "signal":       signal,
        "reward":       reward,                # null when ambiguous
        "request_id":   request_id_var.get(),  # log correlation across Lambdas
    }
    try:
        if queue_url:
            _sqs_client().send_message(
                QueueUrl=queue_url, MessageBody=json.dumps(body)
            )
            log.info("reward dispatched to SQS for %s", response_id)
            emit("RewardDispatched", mode="sqs")
        else:
            apply_reward(store, response_id, user_id_hash, signal, reward)
            emit("RewardDispatched", mode="inline")
    except Exception:
        log.exception("reward dispatch failed for %s", response_id)
        emit("RewardDispatchFailed")
