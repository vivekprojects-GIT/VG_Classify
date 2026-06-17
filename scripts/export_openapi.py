"""Export the frozen /turn OpenAPI contract from the Pydantic models (Ticket 8).

No FastAPI: we assemble a minimal OpenAPI 3.1 document and pull the component
schemas straight from the models via Pydantic's JSON Schema. The models are
the single source of truth, so the committed docs/openapi.json can never drift
from the request/response shapes the handler actually enforces.

    python scripts/export_openapi.py             # print to stdout
    python scripts/export_openapi.py -o ../docs/openapi.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from models import HealthResponse, TurnRequest, TurnResponse

_REF = "#/components/schemas/{model}"


def build_openapi() -> dict:
    schemas: dict = {}
    for name, model in (
        ("TurnRequest", TurnRequest),
        ("TurnResponse", TurnResponse),
        ("HealthResponse", HealthResponse),
    ):
        schema = model.model_json_schema(ref_template=_REF)
        # Pydantic nests sub-models under $defs; lift them to components.schemas.
        schemas.update(schema.pop("$defs", {}))
        schemas[name] = schema

    def _json(ref: str) -> dict:
        return {"application/json": {"schema": {"$ref": f"#/components/schemas/{ref}"}}}

    return {
        "openapi": "3.1.0",
        "info": {
            "title": "APE Classification Service",
            "version": "1.0.0-poc",
            "description": "POST /turn — format-strategy selection + reward "
                           "dispatch. No LLM.",
        },
        "paths": {
            "/turn": {
                "post": {
                    "summary": "Select a format strategy and dispatch the "
                               "previous turn's reward",
                    "requestBody": {"required": True, "content": _json("TurnRequest")},
                    "responses": {
                        "200": {"description": "Strategy selected",
                                "content": _json("TurnResponse")},
                        "422": {"description": "Request validation error"},
                    },
                }
            },
            "/health": {
                "get": {
                    "summary": "Liveness check",
                    "responses": {"200": {"description": "OK",
                                          "content": _json("HealthResponse")}},
                }
            },
        },
        "components": {"schemas": schemas},
    }


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("-o", "--out", help="write to file instead of stdout")
    args = ap.parse_args()
    doc = json.dumps(build_openapi(), indent=2)
    if args.out:
        Path(args.out).write_text(doc, encoding="utf-8")
        print(f"wrote {args.out}")
    else:
        print(doc)
