# GUIDE — ape-classification (developer guide)

The Classification Lambda: `POST /turn` picks an answer-format strategy for
(user, intent) via round-robin → UCB, returns the instruction text, and
dispatches the previous turn's reward to SQS. **No LLM, no secrets, no MongoDB.**

## Layout

```
src/
  main.py            # Lambda entry — def handler(event, context)
  dispatch.py        # HTTP routing (method/path), validation, response shaping
  models.py          # frozen /turn contract (Pydantic = source of truth)
  settings.py        # all env config, one place
  log.py             # JSON structured logging + request id
  metrics.py         # CloudWatch EMF custom metrics
  util/constants.py  # shared string constants
  services/          # logic — framework-free
    turn.py          #   orchestrates a turn (Path B reward, Path A select, degrade)
    scoring.py       #   signals -> one format reward
    selection.py     #   round-robin -> UCB
    reward_dispatch.py / reward_apply.py
  store/dynamo.py    # DynamoDB persistence (read-only on config)
  catalog/           # runtime-only: signals (scoring) + standard_llm fallback
scripts/             # export_openapi
tests/               # *_test.py — pure logic + HTTP dispatch, no AWS
run-configuration-payloads/  # sample invoke events
faas-lambda.yaml     # deploy manifest
```

**Dependency rule:** `dispatch → services → store`, one direction. `catalog` is
inert data; `settings`/`log`/`metrics`/`util` are cross-cutting.

## Run tests

```bash
pip install -r requirements.txt -r requirements.dev.txt
pytest -q                                  # logic + dispatch, no AWS
```

## Config

classify is **read-only** on config. Intents, strategies, instructions, and
policies are created and managed entirely through the **admin UI** (which
writes `ape_dev_config`). There is no seed step in this repo. Until config
exists in the table, every `/turn` degrades to `standard_llm`.

`catalog/` here is NOT config seed data — it's only what classify needs at
runtime: `signals.py` (the code-owned reward scoring) and the `standard_llm`
fallback text in `instructions.py` for when the store is unreachable.

## Deploy

Entry: `src.main.handler` · 1024 MB · 10 s · API Gateway HTTP API `$default`.
See `faas-lambda.yaml` (verify the schema against a reference repo) and
`README.md` for the env vars + IAM. CORS is set on the gateway, not in code.

## Things NOT to "clean up" (deliberate)

- avg_reward / UCB are **derived on read**, never stored (Dynamo can't divide).
- **No seeding here** — config lives in DynamoDB, created/managed by the admin UI;
  classify is read-only on config.
- Reward is **claimed before** the bandit ADD (idempotent; never double-counts).
- Signal scoring is **code-owned** (catalog/signals.py), not read from the DB.
- A store outage **fails loud (503)**, not a silent `standard_llm` 200 — so a
  broken/misconfigured DynamoDB is visible, never masked as healthy.
