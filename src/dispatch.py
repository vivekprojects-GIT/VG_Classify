"""HTTP dispatch for the classification service — no web framework.

API Gateway (HTTP API, payload v2.0) invokes the Lambda with an event dict;
this module turns that into a validated TurnRequest, runs the turn service,
and returns the API Gateway response shape:

    {"statusCode": int, "headers": {...}, "body": "<json string>"}

Pydantic does validation and owns the contract; the gateway does CORS. Kept
separate from lambda_handler.py so it is unit-testable with hand-built events
and a fake store — no AWS needed.

Supports both HTTP API (v2 — requestContext.http.method) and REST API (v1 —
httpMethod) event shapes, so it works whichever gateway type DevOps wires up.
"""
from __future__ import annotations

import base64
import json
from typing import Any, Callable, Dict, Union

from botocore.exceptions import BotoCoreError, ClientError
from pydantic import ValidationError

from log import get_logger, new_request_id, request_id_var
from metrics import emit
from models import TurnRequest
from services.turn import handle_turn

log = get_logger(__name__)

_JSON_HEADERS = {"Content-Type": "application/json"}

StoreOrFactory = Union[Any, Callable[[], Any]]


def _method(event: Dict[str, Any]) -> str:
    rc = event.get("requestContext", {})
    if "http" in rc:                       # HTTP API (v2)
        return rc["http"].get("method", "")
    return event.get("httpMethod", "")     # REST API (v1)


def _path(event: Dict[str, Any]) -> str:
    rc = event.get("requestContext", {})
    if "http" in rc:
        return rc["http"].get("path") or event.get("rawPath", "")
    return event.get("path", "")


def _body(event: Dict[str, Any]) -> str:
    raw = event.get("body") or ""
    if event.get("isBase64Encoded"):
        raw = base64.b64decode(raw).decode("utf-8")
    return raw


def _request_id(event: Dict[str, Any]) -> str:
    headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
    incoming = headers.get("x-request-id")
    return incoming if incoming and len(incoming) <= 64 else new_request_id()


def _resp(status: int, payload: Any, rid: str) -> Dict[str, Any]:
    return {
        "statusCode": status,
        "headers": {**_JSON_HEADERS, "X-Request-Id": rid},
        "body": json.dumps(payload),
    }


def dispatch(event: Dict[str, Any], store: StoreOrFactory) -> Dict[str, Any]:
    """Route one HTTP request. `store` may be a store instance OR a zero-arg
    factory (deferred construction — only /turn ever builds it)."""
    rid = _request_id(event)
    token = request_id_var.set(rid)
    method, path = _method(event), (_path(event).rstrip("/") or "/")
    try:
        if method == "OPTIONS":
            return _resp(204, "", rid)  # CORS preflight — gateway normally answers
        if path.endswith("/health") and method == "GET":
            return _resp(200, {"status": "ok"}, rid)
        if path.endswith("/turn") and method == "POST":
            return _turn(event, store, rid)
        return _resp(404, {"detail": "Not found"}, rid)
    except Exception:
        log.exception("unhandled error on %s %s", method, path)
        emit("ServerError", path=path)
        return _resp(500, {"detail": "Internal server error"}, rid)
    finally:
        log.info("%s %s", method, path)
        request_id_var.reset(token)


def _turn(event: Dict[str, Any], store: StoreOrFactory, rid: str) -> Dict[str, Any]:
    # 1) Parse the JSON body. Malformed JSON -> 400, before any other work.
    raw = _body(event)
    try:
        data = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        return _resp(400, {"detail": "Request body is not valid JSON"}, rid)

    # 2) Validate against the contract. Pydantic enforces required fields and
    #    the signals cap; invalid input -> 422 with the field-level detail.
    try:
        req = TurnRequest.model_validate(data)
    except ValidationError as e:
        emit("ValidationError")
        # e.json() is guaranteed JSON-safe (ctx objects are stringified).
        return _resp(422, {"detail": json.loads(e.json())}, rid)

    # 3) Build the store lazily — this is the ONLY route that needs it, so
    #    /health and bad routes never construct a DynamoDB client.
    if callable(store):
        store = store()
    if store is None:
        return _resp(503, {"detail": "Store not ready"}, rid)

    # 4) Run the turn logic. A DynamoDB failure here is caught below and turned
    #    into a loud 503 (not a fake-healthy 200).
    try:
        resp = handle_turn(store, req)
    except (ClientError, BotoCoreError) as e:
        # The store (DynamoDB) is unreachable/misconfigured — fail LOUD with a
        # clear, diagnosable message instead of a fake-healthy 200. The error
        # code tells you which: ResourceNotFoundException = wrong/missing table,
        # AccessDeniedException = IAM, EndpointConnectionError = region/network.
        code = (
            e.response.get("Error", {}).get("Code")
            if isinstance(e, ClientError)
            else type(e).__name__
        )
        log.exception("DynamoDB store unavailable on /turn")
        emit("StoreUnavailable", error=code or "unknown")
        return _resp(
            503,
            {"detail": f"DynamoDB store unavailable: {code or type(e).__name__}"},
            rid,
        )
    return _resp(200, resp.model_dump(mode="json"), rid)
