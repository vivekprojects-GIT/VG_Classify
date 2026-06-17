"""All environment configuration in one place (Ticket 1.3).

Every knob the app has is on this page. No other module reads os.environ.
No secrets — AWS access is via the Lambda execution role (IAM), never keys.
CORS is configured on API Gateway, not here.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from typing import Optional


@dataclass(frozen=True)
class Settings:
    # --- DynamoDB -----------------------------------------------------------
    table_prefix: str = "ape_dev_"
    # Override only for DynamoDB Local (http://localhost:8000). Never in AWS.
    dynamo_endpoint: Optional[str] = None
    region: Optional[str] = None

    # --- Reward dispatch ----------------------------------------------------
    # Set -> one SQS SendMessage per feedback-bearing turn (the rewards/ app
    # consumes it). Unset -> rewards apply inline, synchronously (local dev /
    # before the queue exists). Either way the learning result is identical.
    reward_queue_url: Optional[str] = None

    # --- Data lifecycle -----------------------------------------------------
    turn_ttl_days: int = 90

    log_level: str = "INFO"

    # Derived table names — single source for every store call.
    @property
    def config_table(self) -> str:
        return f"{self.table_prefix}config"

    @property
    def bandit_table(self) -> str:
        return f"{self.table_prefix}bandit_state"

    @property
    def turn_table(self) -> str:
        return f"{self.table_prefix}turn_record"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings(
        table_prefix=os.getenv("APE_TABLE_PREFIX", "ape_dev_"),
        dynamo_endpoint=os.getenv("APE_DYNAMO_ENDPOINT") or None,
        region=os.getenv("AWS_REGION") or os.getenv("AWS_DEFAULT_REGION") or None,
        reward_queue_url=os.getenv("APE_REWARD_SQS_URL") or None,
        turn_ttl_days=int(os.getenv("APE_TURN_TTL_DAYS", "90")),
        log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
    )
