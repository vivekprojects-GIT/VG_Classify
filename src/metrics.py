"""CloudWatch custom metrics via Embedded Metric Format (EMF).

Printing a specially-shaped JSON line to stdout makes CloudWatch create a
custom metric automatically — Lambda's log router extracts EMF from the log
stream. NO PutMetricData API call, NO extra IAM permission, NO dependency.

Metrics land under namespace `APE/Classify`, dimension `Service=classify`.
Extra keyword fields ride along as queryable properties (Logs Insights) but
are NOT metric dimensions — that keeps metric cardinality (and cost) flat
while still letting you `stats count() by selection_method` in Insights.

A store outage now fails loud (dispatch returns 503 + emits `StoreUnavailable`),
so it's visible both in the HTTP responses and as a metric. Alarm on
`StoreUnavailable > 0` (and/or the API Gateway 5xx rate).
"""
from __future__ import annotations

import json
import sys
import time
from typing import Any

NAMESPACE = "APE/Classify"
_SERVICE = "classify"


def emit(metric: str, value: float = 1.0, unit: str = "Count", **fields: Any) -> None:
    """Emit one EMF metric line. Best-effort — telemetry must never break a turn."""
    try:
        payload = {
            "_aws": {
                "Timestamp": int(time.time() * 1000),
                "CloudWatchMetrics": [
                    {
                        "Namespace": NAMESPACE,
                        "Dimensions": [["Service"]],
                        "Metrics": [{"Name": metric, "Unit": unit}],
                    }
                ],
            },
            "Service": _SERVICE,
            metric: value,
            **fields,
        }
        # EMF must be its own JSON line (not wrapped by the log formatter),
        # so write straight to stdout.
        sys.stdout.write(json.dumps(payload) + "\n")
    except Exception:
        pass
