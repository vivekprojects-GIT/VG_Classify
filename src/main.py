"""Lambda entry point — API Gateway (HTTP API) -> plain handler. No web framework.

Deployment (see faas-lambda.yaml):
    Handler:  main.handler          (src/ is the package root on PYTHONPATH)
    Runtime:  Python 3.x · API Gateway HTTP API, $default route (CORS on gateway)

Pydantic validates the request and owns the OpenAPI contract
(scripts/export_openapi.py). The store is built lazily on the first /turn, so
GET /health and bad routes never construct it — keeping cold starts cheap.
"""
from __future__ import annotations

from typing import Any, Dict

from aws_lambda_typing import context as context_
from aws_lambda_typing import events

from dispatch import dispatch
from log import get_logger, setup_logging
from store.dynamo import DynamoStore

setup_logging()
log = get_logger(__name__)

_store = None  # one store per container; boto3 clients survive invocations


def _get_store() -> DynamoStore:
    global _store
    if _store is None:
        _store = DynamoStore()
        log.info("store ready")
    return _store


def handler(
    event: events.APIGatewayProxyEventV2, context: context_.Context
) -> Dict[str, Any]:
    return dispatch(event, _get_store)
