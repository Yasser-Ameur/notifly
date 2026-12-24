"""Send one real notification through the whole pipeline, with nothing else to install.

  uv run python docs/assets/demo.py          (add --wait to keep the API up afterwards)

Starts the API on 127.0.0.1:8641, an in-process Redis stand-in (fakeredis, a development
dependency) on 8642, a tiny webhook receiver on 8643 and the NotiFly worker, all against a
throwaway SQLite database. It also produces the output shown in the README's hero.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import tempfile
import threading
import time
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import UUID, uuid4

import httpx
from fakeredis import TcpFakeServer

ROOT = Path(__file__).resolve().parents[2]
API = "http://127.0.0.1:8641"
HOOK = "http://127.0.0.1:8643/hooks/orders"
received: list[tuple[str, str, str]] = []


class Receiver(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        received.append((self.path, self.headers.get("X-Correlation-ID", ""), body))
        self.send_response(204)
        self.end_headers()

    def log_message(self, *args: object) -> None:
        pass


# The stand-in has no INFO command, which ARQ calls only to print a line at start up.
WORKER = """
import arq.worker
from notifly.presentation.workers.worker import main

async def no_info(*args):
    pass

arq.worker.log_redis_info = no_info
main()
"""


def serve(server) -> None:
    threading.Thread(target=server.serve_forever, daemon=True).start()


async def add_webhook_channel(application_id: UUID) -> None:
    """The REST API has no channel endpoint yet, so the row is written directly."""
    from notifly.config import get_settings
    from notifly.domain.enums import ChannelType
    from notifly.domain.models.channel import ChannelConfig
    from notifly.infrastructure.db.session import create_engine, create_session_factory
    from notifly.infrastructure.db.uow import create_uow_factory

    engine = create_engine(get_settings())
    now = datetime.now(UTC)
    async with create_uow_factory(create_session_factory(engine))() as uow:
        await uow.channels.add(
            ChannelConfig(
                id=uuid4(),
                application_id=application_id,
                channel_type=ChannelType.WEBHOOK,
                name="webhook",
                created_at=now,
                updated_at=now,
            )
        )
    await engine.dispose()


def until(check, what: str):
    for _ in range(150):
        try:
            if result := check():
                return result
        except httpx.TransportError:
            pass
        time.sleep(0.2)
    raise SystemExit(f"timed out waiting for {what}")


def run(tmp: Path) -> None:
    os.environ.update(
        NOTIFLY_DATABASE_URL=f"sqlite+aiosqlite:///{(tmp / 'demo.db').as_posix()}",
        NOTIFLY_REDIS_URL="redis://127.0.0.1:8642/0",
        PYTHONUTF8="1",  # ARQ logs arrows, which a Windows code page cannot encode
    )
    python = [sys.executable]
    subprocess.run(
        [*python, "-m", "alembic", "upgrade", "head"], cwd=ROOT, check=True, capture_output=True
    )
    redis = TcpFakeServer(("127.0.0.1", 8642))
    redis.handle_error = lambda *args: None  # quiet about connections cut at shutdown
    serve(redis)
    serve(ThreadingHTTPServer(("127.0.0.1", 8643), Receiver))
    log = (tmp / "processes.log").open("w")
    processes = [
        subprocess.Popen([*python, *args], cwd=ROOT, stdout=log, stderr=log)
        for args in (
            ["-m", "uvicorn", "notifly.main:app", "--port", "8641"],
            ["-c", WORKER],
        )
    ]
    try:
        send(httpx.Client(base_url=API, timeout=10))
        if "--wait" in sys.argv:
            print(f"API docs at {API}/docs, press Ctrl+C to stop", flush=True)
            while True:
                time.sleep(1)
    finally:
        for process in processes:
            process.terminate()
            process.wait()
        log.close()


def send(api: httpx.Client) -> None:
    until(lambda: api.get("/health/ready").status_code == 200, "the API")
    app = api.post("/v1/apps", json={"name": "acme"}).raise_for_status().json()
    api.headers["X-Notifly-Key"] = app["api_key"]
    asyncio.run(add_webhook_channel(UUID(app["id"])))
    api.post(
        "/v1/templates",
        json={
            "name": "Order shipped",
            "event": "order_shipped",
            "variables": [{"name": "order", "type": "string"}],
            "channels": {"webhook": {"body": '{"text": "Order {{ order }} has shipped"}'}},
        },
    ).raise_for_status()

    request = {
        "event": "order_shipped",
        "variables": {"order": "4471"},
        "recipients": {"webhook": HOOK},
    }
    key = {"Idempotency-Key": "order-4471-shipped"}
    first = api.post("/v1/notifications", json=request, headers=key)
    notification = first.json()["notification"]
    print(f"POST /v1/notifications  {first.status_code}  {notification['status']}")

    until(lambda: received, "the webhook")
    path, correlation, body = received[0]
    print(f"\nreceiver got POST {path}")
    print(f"  X-Correlation-ID: {correlation}")
    print(f"  {body}")

    url = f"/v1/notifications/{notification['id']}"
    done = until(
        lambda: (r := api.get(url).json())["notification"]["status"] == "sent" and r, "sent"
    )
    delivery = done["deliveries"][0]
    print(f"\nGET /v1/notifications/{{id}}  {done['notification']['status']}")
    print(f"  {delivery['channel_type']}: {delivery['status']}")

    again = api.post("/v1/notifications", json=request, headers=key).json()["notification"]
    print("\nsame Idempotency-Key again")
    print(f"  same notification: {again['id'] == notification['id']}, sends: {len(received)}")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
        run(Path(directory))
