"""Purpose-built DynamoDB store — exactly the operations /turn needs, no more.

This deliberately does NOT emulate a Mongo collection API. Each method maps
to one DynamoDB call shape, per the table spec (APE_POC_DynamoDB_Spec.md):

  {prefix}config        PK entity_type (S)   SK entity_id_version (S) = "id#version"
  {prefix}bandit_state  PK user_id_hash  SK intent_strategy = "intent#strategy"
  {prefix}turn_record   PK response_id (S)   GSI session_ts: session_key (S) + ts (S)
                        TTL on expires_at

Key invariants implemented here:
  • Counters use atomic ADD — two simultaneous rewards both count, no
    read-modify-write, no lost updates.
  • avg_reward and UCB are NEVER stored (Dynamo can't divide in an update;
    deriving on read removes the whole staleness/race class).
  • Receipt reward flip is a CONDITIONAL update on reward_status=PENDING and
    the matching user — idempotent under SQS at-least-once delivery, and
    cross-user reward poisoning is structurally impossible.
"""
from __future__ import annotations

import time
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional

import boto3
from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError

from log import get_logger
from settings import Settings, get_settings
from util.constants import (
    DEFAULT_VERSION,
    REWARD_APPLIED,
    REWARD_PENDING,
    STATUS_ACTIVE,
)

log = get_logger(__name__)


# ----------------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------------

def utcnow_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3]


def new_response_id() -> str:
    # Full 128-bit UUID4 — turn_id is a primary key, so collision risk must be
    # astronomically zero (a collision would silently overwrite a receipt).
    return "t_" + uuid.uuid4().hex


def session_key(user_id_hash: str, session_id: str) -> str:
    return f"{user_id_hash}#{session_id}"


def _to_item(d: Dict[str, Any]) -> Dict[str, Any]:
    """Floats -> Decimal (boto3 requirement); drop None values."""
    out: Dict[str, Any] = {}
    for k, v in d.items():
        if v is None:
            continue
        if isinstance(v, float):
            out[k] = Decimal(str(v))
        elif isinstance(v, dict):
            out[k] = _to_item(v)
        else:
            out[k] = v
    return out


def _from_item(d: Any) -> Any:
    """Decimal -> int/float for clean JSON + arithmetic."""
    if isinstance(d, Decimal):
        return int(d) if d == d.to_integral_value() else float(d)
    if isinstance(d, dict):
        return {k: _from_item(v) for k, v in d.items()}
    if isinstance(d, list):
        return [_from_item(v) for v in d]
    return d


# ----------------------------------------------------------------------------
# Store
# ----------------------------------------------------------------------------

class DynamoStore:
    def __init__(self, settings: Optional[Settings] = None) -> None:
        s = settings or get_settings()
        kwargs: Dict[str, Any] = {}
        if s.region:
            kwargs["region_name"] = s.region
        if s.dynamo_endpoint:  # DynamoDB Local only
            kwargs["endpoint_url"] = s.dynamo_endpoint
        resource = boto3.resource("dynamodb", **kwargs)
        self.config = resource.Table(s.config_table)
        self.bandit = resource.Table(s.bandit_table)
        self.turns = resource.Table(s.turn_table)
        self.ttl_days = s.turn_ttl_days

    # ------------------------------------------------------------------
    # CONFIG — read-only here; the seed script and admin app write it.
    # Reads Query the base table by entity_type and filter status=ACTIVE:
    # config is tiny (≤ a few hundred rows/type), so the runtime stays
    # independent of the GSI's existence/backfill state.
    # ------------------------------------------------------------------

    def _query_all(self, table, **kwargs) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        resp = table.query(**kwargs)
        items.extend(resp.get("Items", []))
        while "LastEvaluatedKey" in resp:
            resp = table.query(ExclusiveStartKey=resp["LastEvaluatedKey"], **kwargs)
            items.extend(resp.get("Items", []))
        return [_from_item(i) for i in items]

    def list_active_intents(self) -> set:
        rows = self._query_all(
            self.config,
            KeyConditionExpression=Key("entity_type").eq("intent"),
            FilterExpression=Attr("status").eq(STATUS_ACTIVE),
        )
        return {r["entity_id"] for r in rows}

    def get_policy_strategies(self, intent: str) -> List[str]:
        """ACTIVE strategy menu for an intent, in seeded (catalog) order.

        Policy rows: entity_id = "intent#strategy", field catalog_rank keeps
        the round-robin visiting order stable (Dynamo's key order is
        lexicographic, which is not the catalog order).
        """
        rows = self._query_all(
            self.config,
            KeyConditionExpression=(
                Key("entity_type").eq("policy")
                & Key("entity_id_version").begins_with(f"{intent}#")
            ),
            FilterExpression=Attr("status").eq(STATUS_ACTIVE),
        )
        rows.sort(key=lambda r: int(r.get("catalog_rank", 999)))
        # Policies leak no strategy unless the strategy itself is ACTIVE.
        active = self._active_strategy_ids()
        return [
            r["strategy_id"]
            for r in rows
            if r.get("strategy_id") and r["strategy_id"] in active
        ]

    def _active_strategy_ids(self) -> set:
        rows = self._query_all(
            self.config,
            KeyConditionExpression=Key("entity_type").eq("strategy"),
            FilterExpression=Attr("status").eq(STATUS_ACTIVE),
        )
        return {r["entity_id"] for r in rows}

    def get_active_instruction(self, strategy_id: str) -> Optional[Dict[str, Any]]:
        """Highest ACTIVE version of a strategy's instruction (v1 < v2 < ...)."""
        rows = self._query_all(
            self.config,
            KeyConditionExpression=(
                Key("entity_type").eq("instruction")
                & Key("entity_id_version").begins_with(f"{strategy_id}#")
            ),
            FilterExpression=Attr("status").eq(STATUS_ACTIVE),
        )
        if not rows:
            return None
        return max(rows, key=lambda r: r.get("version", "v1"))

    def get_strategy_format_type(self, strategy_id: str) -> Optional[str]:
        resp = self.config.get_item(
            Key={
                "entity_type": "strategy",
                "entity_id_version": f"{strategy_id}#{DEFAULT_VERSION}",
            }
        )
        item = resp.get("Item")
        return _from_item(item).get("format_type") if item else None

    # ------------------------------------------------------------------
    # BANDIT STATE — the learning cell for (user, intent)
    # ------------------------------------------------------------------

    def get_or_create_cell(
        self, user_id_hash: str, intent: str, strategies: List[str]
    ) -> List[Dict[str, Any]]:
        """Return all arms of the (user, intent) cell, creating missing ones.

        Creation is a conditional Put (attribute_not_exists) — race-safe:
        two concurrent first-turns can't double-create or reset an arm.
        Returned rows follow the `strategies` (catalog) order so round-robin
        visits arms in the policy-defined sequence.
        """
        # One query for the whole cell: PK = user, SK begins_with "Decision#"
        # returns every arm of (user, "Decision") in a single round-trip.
        existing = {
            r["strategy"]: r
            for r in self._query_all(
                self.bandit,
                KeyConditionExpression=(
                    Key("user_id_hash").eq(user_id_hash)
                    & Key("intent_strategy").begins_with(f"{intent}#")
                ),
            )
        }
        now = utcnow_iso()
        for strategy in strategies:
            if strategy in existing:
                continue  # arm already exists — leave its learned state alone
            row = {
                "user_id_hash":    user_id_hash,
                "intent_strategy": f"{intent}#{strategy}",
                "intent":          intent,
                "strategy":        strategy,
                "count":           0,
                "total_reward":    Decimal("0"),
                "positive_count":  Decimal("0"),
                "negative_count":  Decimal("0"),
                "policy_version":  "v1",
                "ucb_algorithm":   "UCB",
                "last_updated_at": now,
            }
            try:
                # Create the arm only if it doesn't exist yet. The condition
                # makes this race-safe: two concurrent first-turns can't both
                # create (or one reset the other) — the loser gets the error.
                self.bandit.put_item(
                    Item=row,
                    ConditionExpression="attribute_not_exists(user_id_hash)",
                )
                existing[strategy] = _from_item(row)
            except ClientError as e:
                if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
                    raise
                # Lost the race — the other writer's row is fine; re-read it.
                resp = self.bandit.get_item(
                    Key={
                        "user_id_hash": user_id_hash,
                        "intent_strategy": f"{intent}#{strategy}",
                    }
                )
                if resp.get("Item"):
                    existing[strategy] = _from_item(resp["Item"])
        return [existing[s] for s in strategies if s in existing]

    def bump_serve_count(self, user_id_hash: str, intent: str, strategy: str) -> None:
        """count += 1 at SELECT time (atomic ADD). total_reward only moves
        when feedback arrives — `count` means 'times served'."""
        self.bandit.update_item(
            Key={
                "user_id_hash": user_id_hash,
                "intent_strategy": f"{intent}#{strategy}",
            },
            UpdateExpression="ADD #c :one SET last_updated_at = :now",
            ExpressionAttributeNames={"#c": "count"},
            ExpressionAttributeValues={":one": 1, ":now": utcnow_iso()},
        )

    def apply_reward_counters(
        self, user_id_hash: str, intent: str, strategy: str, reward: float
    ) -> None:
        """The learning write: one atomic ADD on the arm's counters.

        positive_count/negative_count are FRACTIONAL pseudo-counts (a +0.5
        reward adds 0.5) — kept exact for Beta(α,β) curves and a future
        Thompson upgrade. avg/UCB are derived at read time, never stored.
        """
        r = Decimal(str(reward))           # boto3 needs Decimal, not float
        pos = r if r > 0 else Decimal("0")  # the positive part (0 if reward < 0)
        neg = -r if r < 0 else Decimal("0")  # the magnitude of the negative part
        self.bandit.update_item(
            Key={
                "user_id_hash": user_id_hash,
                "intent_strategy": f"{intent}#{strategy}",
            },
            # ADD is an ATOMIC increment server-side — no read-modify-write, so
            # two rewards landing at the same instant both count (race-free).
            UpdateExpression=(
                "ADD total_reward :r, positive_count :p, negative_count :n "
                "SET last_updated_at = :now"
            ),
            ExpressionAttributeValues={
                ":r": r, ":p": pos, ":n": neg, ":now": utcnow_iso(),
            },
        )

    # ------------------------------------------------------------------
    # TURN RECORD — the receipt per answered question
    # ------------------------------------------------------------------

    def write_pending_response(self, doc: Dict[str, Any]) -> None:
        item = {
            **doc,
            "session_key": session_key(
                doc["user_id_hash"], doc["session_id_optional"]
            ),
            "reward_status": REWARD_PENDING,
            "expires_at": int(time.time()) + self.ttl_days * 86400,
        }
        # Guard against the (astronomically unlikely) response_id collision:
        # fail LOUD instead of silently overwriting an existing receipt. With
        # full-UUID ids this should never fire — but a corrupted reward is far
        # worse than a rare retryable error, so we make it impossible.
        try:
            self.turns.put_item(
                Item=_to_item(item),
                ConditionExpression="attribute_not_exists(response_id)",
            )
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                log.error("response_id collision on %s — turn not persisted",
                          item["response_id"])
                raise
            raise

    def get_response(self, response_id: str) -> Optional[Dict[str, Any]]:
        # ConsistentRead=True: the reward path must see the receipt that the
        # SELECT path just wrote (a stale read could miss a just-served turn).
        resp = self.turns.get_item(
            Key={"response_id": response_id}, ConsistentRead=True
        )
        item = resp.get("Item")
        return _from_item(item) if item else None

    def get_latest_pending_response(
        self, user_id_hash: str, session_id: str
    ) -> Optional[Dict[str, Any]]:
        """Newest PENDING receipt for (user, session) — the reward target.

        Signals always concern the last answer served in the same session,
        so no client pointer is needed. Queries the session_ts GSI
        newest-first; the filter runs server-side per page.
        """
        kwargs = dict(
            IndexName="session_ts",                  # GSI: PK session_key, SK ts
            KeyConditionExpression=Key("session_key").eq(
                session_key(user_id_hash, session_id)  # = "user#session"
            ),
            FilterExpression=Attr("reward_status").eq(REWARD_PENDING),  # un-rewarded
            ScanIndexForward=False,                  # ts DESCENDING (newest first)
            Limit=25,
        )
        resp = self.turns.query(**kwargs)
        # Walk pages newest-first; the first PENDING row is the turn to reward.
        while True:
            items = resp.get("Items", [])
            if items:
                return _from_item(items[0])
            lek = resp.get("LastEvaluatedKey")
            if not lek:
                return None  # no pending turn in this session
            resp = self.turns.query(ExclusiveStartKey=lek, **kwargs)

    def mark_response_rewarded(
        self,
        response_id: str,
        user_id_hash: str,
        signal: str,
        normalized_reward: Optional[float],
    ) -> bool:
        """Atomically flip PENDING -> APPLIED. False = condition failed
        (already applied, or not this user's receipt) — never double-counts."""
        try:
            self.turns.update_item(
                Key={"response_id": response_id},
                UpdateExpression=(
                    "SET reward_status = :applied, #sig = :sig, "
                    "normalized_reward = :r, rewarded_at = :now"
                ),
                # The idempotency + security guard, in one condition: only flip
                # if it's still PENDING (so a duplicate SQS delivery is a no-op)
                # AND belongs to this user (so no cross-user reward injection).
                ConditionExpression=(
                    "reward_status = :pending AND user_id_hash = :u"
                ),
                ExpressionAttributeNames={"#sig": "signal"},
                ExpressionAttributeValues={
                    ":applied": REWARD_APPLIED,
                    ":pending": REWARD_PENDING,
                    ":u": user_id_hash,
                    ":sig": signal,
                    ":r": (
                        Decimal(str(normalized_reward))
                        if normalized_reward is not None
                        else None
                    ),
                    ":now": utcnow_iso(),
                },
            )
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise
