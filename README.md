# APE Classification Service (`classify/`)

The **Classification Lambda** — answers `POST /turn`: validates the request, picks an
answer-format strategy for (user, intent) via round-robin → UCB, returns the
instruction text, and dispatches the previous turn's reward to SQS.

```
Client / Orchestrator ─▶ API Gateway ─▶ THIS APP (plain Lambda handler)
                          (HTTP API,      │ read config, read/write learning,
                           CORS, throttle)│ write turn receipts
                                          ▼
                                       DynamoDB
                                          │
                                          └─▶ SQS ape-reward  (reward dispatch; consumed
                                                               by the rewards/ app)
```

No LLM. No secrets. No MongoDB. **No web framework** — a single-endpoint service
(`POST /turn` + `GET /health`) does not need FastAPI; the raw Lambda handler routes
and Pydantic validates. Runtime deps are just **pydantic + boto3**. The bandit cell
is **(user_id_hash, intent)** — no domain, no topic, anywhere.

---

## Why no FastAPI

This app has exactly one real endpoint, so the framework earned its place only in
the multi-endpoint admin app, not here. What we kept and what the gateway handles:

| Concern | Here |
|---|---|
| Routing | `src/dispatch.py` — method + path dispatch (2 routes) |
| Request validation | **Pydantic** (`TurnRequest.model_validate`) — same models as before |
| OpenAPI contract (Ticket 8) | **Pydantic** schema → `scripts/export_openapi.py` → `docs/openapi.json` |
| CORS | **API Gateway** (configured on the gateway, not in code) |
| Cold start | smaller — no Starlette/FastAPI/Mangum import |

The `handler.py` supports both HTTP API (v2) and REST API (v1) event shapes.

---

## Folder structure

```
classify/
├── faas-lambda.yaml         # deploy manifest (handler: src.main.handler)
├── pyproject.toml · tox.ini # packaging + test runner
├── requirements.txt         # pydantic + boto3 ONLY
├── requirements.dev.txt     # pytest, ruff
├── .lambdaignore            # excluded from the deployed package
├── .github/workflows/ci.yml # lint + test on push/PR
├── .vg_nt/                  # org tooling/governance (placeholder; restore internally)
├── run-configuration-payloads/
│   └── payload.json         # sample API Gateway invoke event
├── src/
│   ├── main.py              # Lambda entry: def handler(event, context)
│   ├── dispatch.py          # HTTP dispatch: route, validate, shape response
│   ├── settings.py          # ALL environment configuration, one place
│   ├── log.py               # JSON structured logging + per-request id
│   ├── metrics.py           # CloudWatch EMF custom metrics
│   ├── models.py            # the FROZEN /turn contract (Pydantic = source of truth)
│   ├── util/constants.py    # shared string constants
│   ├── services/
│   │   ├── scoring.py       # signals -> one format reward (two-axis firewall)
│   │   ├── selection.py     # round-robin -> UCB (pure functions)
│   │   ├── turn.py          # the SELECT path (store errors propagate -> 503)
│   │   ├── reward_dispatch.py  # SQS dispatch (or inline apply when no queue)
│   │   └── reward_apply.py  # atomic reward write (same logic the rewards app runs)
│   ├── store/
│   │   └── dynamo.py        # purpose-built DynamoDB store (no Mongo emulation)
│   └── catalog/             # RUNTIME-ONLY: signals.py (code-owned scoring)
│       └── signals.py       # signal catalog + reward scale
├── scripts/
│   └── export_openapi.py    # emit the frozen contract from the Pydantic models
└── tests/
    ├── main_test.py         # handler entry test (from src import main)
    ├── handler_test.py      # routing + validation + response shaping, no AWS
    ├── scoring_test.py      # pure-logic tests
    └── selection_test.py
```

**Design rule the structure encodes:** the HTTP layer (`dispatch.py`) does routing +
validation only, services do logic, the store does persistence, catalogs are data.
The services/store/catalog layers are framework-free — which is exactly why dropping
FastAPI touched only the thin HTTP shell. The app does **no seeding at boot**: config
lives in DynamoDB and is owned by the seed script + admin console, so UI edits survive
every cold start.

---

## Telemetry (CloudWatch — automatic on deploy)

No agent, no extra IAM, no dependency. Two things surface the moment the Lambda runs:

- **Structured JSON logs** → CloudWatch Logs. Every line is JSON (`timestamp`,
  `level`, `request_id`, `logger`, `message`) so **Logs Insights** can query by
  field, e.g. `stats count() by selection_method`. Each line carries the
  `request_id` (honored from `X-Request-Id` or minted) for end-to-end correlation.
- **Custom metrics via EMF** (Embedded Metric Format) → CloudWatch Metrics,
  namespace `APE/Classify`, dimension `Service=classify`. CloudWatch extracts
  these from the log stream automatically — no `PutMetricData`, no IAM.

| Metric | Fires when | Why you watch it |
|---|---|---|
| `TurnServed` (+ `selection_method` property) | each successful turn | volume; the round_robin→ucb shift (the demo's story) |
| `StoreUnavailable` (+ `error` code) | DynamoDB unreachable/misconfigured → **503** | **the key alarm** — a dead/misconfigured store fails loud (no fake-healthy 200); `error` shows the boto3 code (ResourceNotFound = wrong table, AccessDenied = IAM, etc.) |
| `UnmappedIntent` (+ `suggested_intent`) | orchestrator sent an unknown intent | taxonomy backlog |
| `AmbiguousSignal` | contradictory feedback in one turn | feedback-quality signal |
| `RewardDispatched` (+ `mode=sqs\|inline`) | reward sent/applied | the learning loop is live |
| `RewardDispatchFailed` | dispatch raised | rewards being lost |
| `ValidationError` / `ServerError` | 422 / 500 | client-contract or internal problems |

Base Lambda metrics (invocations, errors, duration, throttles, concurrency) are
emitted by the platform for free. **Recommended first alarm:** `StoreUnavailable > 0`
(or the API Gateway 5xx rate). Not yet wired (hardening backlog): X-Ray tracing.

## Deployment contract (for DevOps)

| Setting | Value |
|---|---|
| Handler | `src.main.handler` |
| Runtime | Python 3.12 |
| Memory / Timeout | 1024 MB / 10 s |
| Trigger | API Gateway HTTP API, `$default` route |
| CORS | Configure on the gateway (allow the S3 site origin; methods GET, POST, OPTIONS) |
| Package | zip of this folder with `pip install -r requirements.txt -t .` (or container) |

### Environment variables (no secrets — IAM does auth)

| Var | Default | Meaning |
|---|---|---|
| `APE_TABLE_PREFIX` | `ape_dev_` | DynamoDB table name prefix (`ape_dev_config`, `ape_dev_bandit_state`, `ape_dev_turn_record`) |
| `APE_REWARD_SQS_URL` | *(unset)* | Reward queue URL. **Unset → rewards apply inline, synchronously** (fine for local dev / before the queue exists). Set → one `SendMessage` per feedback-bearing turn. |
| `APE_TURN_TTL_DAYS` | `90` | Turn-receipt auto-expiry (DynamoDB TTL). |
| `AWS_REGION` | from Lambda | Region. |
| `APE_DYNAMO_ENDPOINT` | *(unset)* | Override for DynamoDB Local (e.g. `http://localhost:8000`). Never set in AWS. |
| `LOG_LEVEL` | `INFO` | Logging level. |

### IAM (execution role)

- `dynamodb:GetItem, Query, PutItem, UpdateItem` on `{prefix}config`, `{prefix}bandit_state`,
  `{prefix}turn_record` **and their indexes** (`.../index/*`)
- `sqs:SendMessage` on the `ape-reward` queue
- CloudWatch Logs (`logs:CreateLogGroup/CreateLogStream/PutLogEvents`)

---

## Run tests

```bash
pip install -r requirements.txt -r requirements.dev.txt
pytest -q                              # pure logic + HTTP dispatch, no AWS
```

## Config

classify is **read-only** on config. Intents, strategies, instructions, and
policies are created and managed entirely through the **admin UI** (which writes
`ape_dev_config`). There is no seed step in this repo. Until config exists in the
table, every `/turn` degrades to `standard_llm`.

Export the frozen contract: `python scripts/export_openapi.py -o ../docs/openapi.json`

---

## The /turn flow (what this app actually does per request)

1. **Route + validate** (`handler.py`): match method/path; `TurnRequest.model_validate`
   the body (bad body → 422 automatically, no hand-written checks).
2. **Score signals** (Path B input): the signal list collapses to ONE format reward
   in [-1, +1], or `None` when signals are ambiguous. Politeness can never move the
   format axis (the firewall).
3. **Dispatch reward**: find the newest PENDING receipt for (user, session); send
   `{response_id, user_id_hash, signal, reward}` to SQS (or apply inline if no queue).
4. **SELECT** (Path A): validate intent against ACTIVE intents (unknown → `unmapped`
   + `suggested_intent`), load the policy menu, get-or-create the bandit cell,
   round-robin → UCB, bump the serve counter (atomic ADD), look up the ACTIVE
   instruction, write the PENDING receipt, return strategy + instruction.
5. **Fail loud on store outage**: if DynamoDB is unreachable/misconfigured during
   SELECT, the boto3 error propagates and the handler returns **503** with a clear
   `"DynamoDB store unavailable: <code>"` message (+ a `StoreUnavailable` metric).
   No silent degrade — a broken store must be visible, not masked as a healthy 200.
   (Config merely *empty* is not an outage: that returns 200 with `standard_llm` and
   no instruction — the "not configured yet" state.)
