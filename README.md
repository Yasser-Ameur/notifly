<div align="center">

<img src="docs/assets/mark.svg" width="112" alt="The NotiFly mark: one coral dot branching into three white dots on a violet tile">

<h1 align="center">NotiFly</h1>

**One REST API that sends a notification to many channels.**<br>
Email, Slack, Discord, Teams and webhooks, behind a transactional outbox that commits each notification before anything is sent.

[![Image](https://img.shields.io/github/actions/workflow/status/Yasser-Ameur/notifly/container.yml?branch=master&label=image&style=flat-square)](https://github.com/Yasser-Ameur/notifly/actions/workflows/container.yml)
[![License](https://img.shields.io/github/license/Yasser-Ameur/notifly?style=flat-square&color=555555)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.13-6d35c9?style=flat-square)](pyproject.toml)

[Features](#features) · [Try it](#try-it) · [How it works](#how-it-works) · [Delivery](#what-delivery-means) · [Run it](#run-it) · [Status](#status)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/hero-dark.webp 1x, docs/assets/hero-dark@2x.webp 2x">
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/hero-light.webp 1x, docs/assets/hero-light@2x.webp 2x">
  <img alt="The API reference page listing the notification and operations endpoints, with a terminal showing one notification arriving at a webhook receiver and being marked sent" src="docs/assets/hero-dark.webp" width="960">
</picture>

<sub>A real run of <a href="docs/assets/demo.py">demo.py</a> with an invented order number.</sub>

</div>

> [!IMPORTANT]
> There is no API endpoint for configuring channels yet. Until there is, each channel is a row you add to the database yourself ([how](#add-a-channel)).

## Features

| You get | What it does |
|---|---|
| **Five channels** | Email over SMTP, Slack, Discord and Microsoft Teams webhooks, and any HTTP endpoint. One notification can target several at once. |
| **Templates** | One body per channel, with declared variables, rendered by sandboxed Jinja2 when the notification is accepted. |
| **Retries and dead letters** | Temporary failures are retried with exponential backoff. What still fails is listed, and can be retried by hand. |
| **Idempotency** | Repeat a request with the same `Idempotency-Key` and you get the same notification back. A different payload under that key is refused. |
| **Scheduling and cancel** | Set `scheduled_at` to send later. The schedule lives in the database. |
| **Rate limits** | A per minute limit for each application and channel. |
| **Keys and audit** | API keys are stored as PBKDF2 hashes, and changes to notifications and deliveries are written to an audit log. |

## Try it

You need git, [uv](https://docs.astral.sh/uv/) and Python 3.13. Redis is not needed for this: the demo brings a stand-in.

**1. Get the code**

```bash
git clone https://github.com/Yasser-Ameur/notifly.git && cd notifly
uv sync --extra dev
```

**2. Send a notification through the real API and worker**

```bash
uv run python docs/assets/demo.py
```

It starts the API, the worker and a small webhook receiver on ports 8641 to 8643, against a temporary database, then prints:

```
POST /v1/notifications  201  pending

receiver got POST /hooks/orders
  X-Correlation-ID: 2e96173951b54728913a518bb556a581
  {"text":"Order 4471 has shipped"}

GET /v1/notifications/{id}  sent
  webhook: sent

same Idempotency-Key again
  same notification: True, sends: 1
```

**3. Browse the API**

Run it again with `--wait` and open <http://127.0.0.1:8641/docs>.

## How it works

```mermaid
flowchart TB
    client["Your service"] -->|REST and API key| api["FastAPI"]
    api -->|one transaction| db[("Database<br/>notification, deliveries, outbox")]
    db --> relay["Outbox relay<br/>in the worker"]
    relay --> redis[("Redis queue")]
    redis --> disp["Dispatcher<br/>in the worker"]
    disp --> out["Email, Slack, Discord,<br/>Teams, webhooks"]
```

The API never calls a provider. It writes the notification, one delivery per channel and an outbox event together, and the worker takes it from there. [Architecture](docs/architecture.md) has the layers and state machines.

## What delivery means

- **Accepted is durable.** Once the API answers, the notification is committed. If the worker is not running, its outbox event waits.
- **A send can repeat.** A request that times out is tried again even if the receiver got it, and a worker that dies before saving the result can send again. Receivers should tolerate duplicates.
- **Check the deliveries.** A notification's status counts only finished deliveries, so it can read `sent` while another channel is still waiting to retry.
- **Failures end somewhere visible.** A delivery gets 3 attempts by default, and a webhook based channel also retries a few times within each attempt. Permanent errors are not retried. When all of a notification's deliveries fail, it appears under `GET /v1/operations/deadletters`.
- **Known gaps.** A notification can stay `pending` for good in two ways. If handing it to Redis raises an error, the relay marks the event failed and never tries it again. If the dispatch job itself raises, for example when Redis drops during the rate limit check, nothing runs it again. The retry endpoint refuses such a notification, so delivery is not guaranteed today.

## Run it

The API and the worker are two processes that share a database and a Redis server.

```bash
export NOTIFLY_DATABASE_URL="sqlite+aiosqlite:///./notifly.db"
export NOTIFLY_REDIS_URL="redis://localhost:6379/0"
uv run alembic upgrade head
uv run uvicorn notifly.main:app    # first terminal
uv run notifly-worker              # second terminal, same two variables
```

The SQLite driver comes with `uv sync --extra dev`. In PowerShell, set the variables like this, in both terminals, then run the same `uv` commands:

```powershell
$env:NOTIFLY_DATABASE_URL = "sqlite+aiosqlite:///./notifly.db"
$env:NOTIFLY_REDIS_URL = "redis://localhost:6379/0"
$env:PYTHONUTF8 = "1"   # lets the worker print its log lines on Windows
```

An image of the API is published as `ghcr.io/yasser-ameur/notifly:latest`. It has no SQLite driver, so give it a PostgreSQL URL (`postgresql+asyncpg://...`) and a Redis URL, and run the worker from it with the command `notifly-worker`. That setup has not been tested.

Do not expose this to the public internet as it stands:

- `POST /v1/apps` needs no key, and any key can list every application.
- A key holder chooses the URL of a webhook, Slack, Discord or Teams send, so they can make the worker call internal addresses, and a webhook channel sends its token and headers there.
- Channel passwords, tokens and webhook URLs are stored unencrypted.

<details>
<summary><b>First calls</b></summary>

<br>

```bash
# create an application; the key is shown once
curl -s -X POST http://localhost:8000/v1/apps \
  -H "Content-Type: application/json" -d '{"name": "acme"}'

# create a template, using that key
curl -s -X POST http://localhost:8000/v1/templates \
  -H "X-Notifly-Key: notifly_..." -H "Content-Type: application/json" \
  -d '{"name": "welcome", "event": "user_welcome",
       "variables": [{"name": "name", "type": "string"}],
       "channels": {"email": {"subject": "Welcome, {{ name }}", "body": "Hi {{ name }}"}}}'

# send
curl -s -X POST http://localhost:8000/v1/notifications \
  -H "X-Notifly-Key: notifly_..." -H "Idempotency-Key: welcome-alice-1" \
  -H "Content-Type: application/json" \
  -d '{"event": "user_welcome", "variables": {"name": "Alice"},
       "recipients": {"email": "alice@example.com"}}'
```

The request is accepted, but that delivery fails until the application has an email channel.

</details>

### Add a channel

A channel is one row per application and channel type. [`add_webhook_channel` in the demo](docs/assets/demo.py) shows the code; pass provider settings as `config`.

<details>
<summary><b>Settings and recipients per channel</b></summary>

<br>

| Channel | Recipient | Settings in `config` |
|---|---|---|
| `email` | An address | `host`, `from_address`, and optionally `port` (587), `username`, `password`, `use_starttls` (on), `use_tls` |
| `slack` | The incoming webhook URL | Optionally `username`, `icon_emoji`, `icon_url`, `channel` |
| `discord` | The webhook URL | Optionally `username`, `avatar_url`, `tts` |
| `teams` | The incoming webhook URL | Optionally `title`, `theme_color` (added beside the Adaptive Card, so Teams may not show them) |
| `webhook` | Any URL | Optionally `method`, `as_json` (on, so the body must be JSON), `headers`, `token`, `username`, `password` |

The row also holds `enabled`, `max_attempts`, `retry_backoff_seconds` and `rate_limit_per_minute`.

</details>

<details>
<summary><b>Operations endpoints and probes</b></summary>

<br>

| Endpoint | What it does |
|---|---|
| `GET /v1/operations/notifications`, `deliveries` | Query what was sent and what happened. |
| `GET /v1/operations/deadletters` | Notifications whose deliveries all failed. |
| `POST /v1/operations/notifications/{id}/retry` | Sends the failed deliveries again. |
| `GET /v1/operations/audit` | The audit log. |
| `GET /health/live`, `/health/ready` | Liveness, and readiness with a database check. |
| `GET /health/metrics` | Prometheus metrics of the API process. |

</details>

## Status

| Checked | Not checked |
|---|---|
| 363 tests with 99 percent coverage, ruff and strict mypy, run on Windows with SQLite and a fake Redis | PostgreSQL and a real Redis server |
| One webhook notification end to end, with [`demo.py`](docs/assets/demo.py) | Sending to real SMTP, Slack, Discord or Teams accounts |
| The container image builds in CI | Tests do not run in CI, and there is no compose file |

There is no client SDK. Some pages under `docs/` still mention one, along with other things that are not in the code; where they disagree with this page, trust the code.

## Contributing

[`CONTRIBUTING.md`](CONTRIBUTING.md) has the checks: `ruff`, `mypy --strict src` and `pytest`. More reading: [API](docs/api.md), [providers](docs/providers.md), [deployment](docs/deployment.md) and [examples](docs/examples.md).

## License

[MIT](LICENSE).
