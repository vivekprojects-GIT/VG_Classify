"""Tests for the no-framework HTTP dispatch — hand-built API Gateway events,
a fake store, no AWS. Covers routing, validation, and response shaping; the
turn logic itself is tested in test_scoring/test_selection."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from botocore.exceptions import ClientError

import dispatch as dispatch_mod
from dispatch import dispatch
from models import Classification, StrategyInstruction, TurnResponse


class FakeStore:
    """Not callable -> dispatch uses it directly; never touches AWS."""


class UnreachableStore:
    """Simulates DynamoDB being unreachable/misconfigured: the first store
    call the SELECT path makes raises a boto3 ClientError."""

    def list_active_intents(self):
        raise ClientError(
            {"Error": {"Code": "ResourceNotFoundException"}}, "Query"
        )


def _event(method, path, body=None, headers=None):
    return {
        "requestContext": {"http": {"method": method, "path": path}},
        "rawPath": path,
        "headers": headers or {},
        "body": json.dumps(body) if isinstance(body, (dict, list)) else body,
        "isBase64Encoded": False,
    }


def _fixed_turn(store, req):
    return TurnResponse(
        turn_id="t_test",
        session_id=req.session_id,
        user_id=req.user_id,
        classification=Classification(intent=req.classification.intent),
        selected_strategy="standard_llm",
        selection_method="round_robin",
        instruction=StrategyInstruction(
            strategy="standard_llm", version="v1", text="..."
        ),
    )


_VALID_BODY = {
    "user_id": "u1",
    "session_id": "s1",
    "classification": {"intent": "Decision"},
    "signals": [],
}


def test_health_needs_no_store():
    r = dispatch(_event("GET", "/health"), store=None)
    assert r["statusCode"] == 200
    assert json.loads(r["body"]) == {"status": "ok"}


def test_unknown_route_is_404():
    assert dispatch(_event("GET", "/nope"), store=None)["statusCode"] == 404


def test_options_preflight_is_204():
    assert dispatch(_event("OPTIONS", "/turn"), store=None)["statusCode"] == 204


def test_rest_api_v1_event_shape_also_works():
    # REST API (v1) uses httpMethod/path instead of requestContext.http
    ev = {"httpMethod": "GET", "path": "/health", "headers": {}}
    assert dispatch(ev, store=None)["statusCode"] == 200


def test_turn_invalid_json_is_400():
    ev = _event("POST", "/turn", body="{not json")
    assert dispatch(ev, store=FakeStore())["statusCode"] == 400


def test_turn_validation_error_is_422():
    r = dispatch(_event("POST", "/turn", {"user_id": "u1"}), store=FakeStore())
    assert r["statusCode"] == 422
    assert "detail" in json.loads(r["body"])


def test_turn_happy_path_is_200(monkeypatch):
    monkeypatch.setattr(dispatch_mod, "handle_turn", _fixed_turn)
    r = dispatch(_event("POST", "/turn", _VALID_BODY), store=FakeStore())
    assert r["statusCode"] == 200
    out = json.loads(r["body"])
    assert out["selected_strategy"] == "standard_llm"
    assert r["headers"]["X-Request-Id"]


def test_store_factory_is_called_only_for_turn(monkeypatch):
    monkeypatch.setattr(dispatch_mod, "handle_turn", _fixed_turn)
    built = {"n": 0}

    def factory():
        built["n"] += 1
        return FakeStore()

    dispatch(_event("GET", "/health"), store=factory)
    assert built["n"] == 0                      # health never builds the store
    dispatch(_event("POST", "/turn", _VALID_BODY), store=factory)
    assert built["n"] == 1                       # /turn does


def test_request_id_is_echoed_from_header(monkeypatch):
    monkeypatch.setattr(dispatch_mod, "handle_turn", _fixed_turn)
    r = dispatch(
        _event("POST", "/turn", _VALID_BODY, headers={"x-request-id": "trace-123"}),
        store=FakeStore(),
    )
    assert r["headers"]["X-Request-Id"] == "trace-123"


def test_store_unavailable_returns_503_with_dynamodb_message():
    # Real handle_turn runs against an unreachable store -> the boto3 error
    # propagates and dispatch turns it into a loud, diagnosable 503.
    r = dispatch(_event("POST", "/turn", _VALID_BODY), store=UnreachableStore())
    assert r["statusCode"] == 503
    detail = json.loads(r["body"])["detail"]
    assert "DynamoDB store unavailable" in detail
    assert "ResourceNotFoundException" in detail
