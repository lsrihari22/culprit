"""HTTP API and web page: incidents, live updates, alerts from Alertmanager, and metrics about Culprit itself."""

import asyncio
import hmac
import logging
import threading
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal

import psycopg
from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from psycopg.rows import DictRow, dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool
from pydantic import BaseModel

from culprit.config import Settings
from culprit.config import settings as default_settings
from culprit.explain import ExplainError, explain
from culprit.store import add_alert, resolve_alert

log = logging.getLogger("culprit.api")

WEB = Path(__file__).resolve().parent.parent / "web" / "dist"
PING = 15  # seconds between signs of life on an idle stream, so that proxies keep it open


class Alert(BaseModel):
    status: Literal["firing", "resolved"]
    labels: dict[str, str] = {}
    annotations: dict[str, str] = {}
    startsAt: datetime
    endsAt: datetime | None = None
    fingerprint: str


class AlertmanagerMessage(BaseModel):
    alerts: list[Alert]


class Live:
    """Listens for changes in PostgreSQL and passes the incident ids on to every open page."""

    def __init__(self, database_url: str) -> None:
        self.database_url = database_url
        self.listeners: set[asyncio.Queue[int | None]] = set()
        self.loop = asyncio.get_running_loop()
        self.stopping = threading.Event()
        self.thread = threading.Thread(target=self.listen, name="live", daemon=True)
        self.thread.start()

    def listen(self) -> None:
        while not self.stopping.is_set():
            try:
                with psycopg.connect(self.database_url, autocommit=True) as conn:
                    conn.execute("LISTEN incidents")
                    while not self.stopping.is_set():
                        for message in conn.notifies(timeout=1):
                            self.loop.call_soon_threadsafe(self.publish, int(message.payload))
            except psycopg.OperationalError as error:
                log.error("Live updates: %s. Trying again in 5 s", error)
                self.stopping.wait(5)

    def publish(self, id_: int | None) -> None:
        for queue in self.listeners:
            queue.put_nowait(id_)

    async def events(self) -> AsyncIterator[str]:
        queue: asyncio.Queue[int | None] = asyncio.Queue()
        self.listeners.add(queue)
        try:
            yield "retry: 2000\n\n"
            while True:
                try:
                    id_ = await asyncio.wait_for(queue.get(), PING)
                except TimeoutError:
                    yield ": still here\n\n"
                    continue
                if id_ is None:
                    return
                yield f"event: incident\ndata: {id_}\n\n"
        finally:
            self.listeners.discard(queue)

    def close(self) -> None:
        self.stopping.set()
        self.publish(None)
        self.thread.join(timeout=3)


def create_app(settings: Settings = default_settings) -> FastAPI:
    pool: ConnectionPool[psycopg.Connection[DictRow]] = ConnectionPool(
        settings.database_url,
        min_size=1,
        max_size=8,
        open=False,
        kwargs={"autocommit": True, "row_factory": dict_row},
        check=ConnectionPool.check_connection,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        pool.open()
        app.state.live = Live(settings.database_url)
        yield
        app.state.live.close()
        pool.close()

    app = FastAPI(title="Culprit", lifespan=lifespan)

    def database() -> Iterator[psycopg.Connection[DictRow]]:
        with pool.connection(timeout=5) as conn:
            yield conn

    Database = Annotated[psycopg.Connection[DictRow], Depends(database)]

    @app.get("/api/incidents")
    def list_incidents(db: Database, limit: int = 50) -> list[dict[str, Any]]:
        return db.execute(
            "SELECT id, title, source, started_at, detected_at, resolved_at,"
            " report #>> '{suspects,0,service}' AS suspect, report ->> 'confidence' AS confidence"
            " FROM incidents ORDER BY started_at DESC, id DESC LIMIT %s",
            [min(max(limit, 1), 200)],
        ).fetchall()

    @app.get("/api/incidents/{id_}")
    def get_incident(id_: int, db: Database) -> dict[str, Any]:
        row = db.execute(
            "SELECT id, title, source, started_at, detected_at, resolved_at, report, explanation,"
            " ARRAY(SELECT a.title FROM alerts a WHERE incident_id = incidents.id ORDER BY a.started_at) AS alerts"
            " FROM incidents WHERE id = %s",
            [id_],
        ).fetchone()
        if row is None:
            raise HTTPException(404, "No such incident")
        return row

    @app.get("/api/status")
    def get_status(db: Database) -> dict[str, Any]:
        row = db.execute(
            "SELECT max(last_bucket) AS newest, coalesce(sum(next_offset), 0)::bigint AS messages FROM progress"
        ).fetchone()
        assert row is not None
        services = db.execute("SELECT count(*) AS n FROM (SELECT DISTINCT owner FROM series) s WHERE owner !~ '>'")
        found = services.fetchone()
        return {
            "newest": row["newest"] or None,
            "messages": row["messages"],
            "services": found["n"] if found else 0,
            "explain": bool(settings.explain),
        }

    explaining = threading.Lock()

    @app.post("/api/incidents/{id_}/explain")
    def explain_incident(id_: int, db: Database) -> dict[str, Any]:
        """Ask the language model, once per incident: a model call can cost money and this API has no login."""
        with explaining:
            incident = get_incident(id_, db)
            if incident["explanation"]:
                return incident["explanation"]
            if not (incident["report"] or {}).get("suspects"):
                raise HTTPException(409, "There is no report to explain yet")
            try:
                result = explain(incident["report"], settings)
            except ExplainError as error:
                raise HTTPException(503, str(error)) from error
            db.execute("UPDATE incidents SET explanation = %s WHERE id = %s", [Jsonb(result), id_])
            return result

    @app.post("/api/alerts", status_code=202)
    def receive_alerts(message: AlertmanagerMessage, authorization: Annotated[str, Header()] = "") -> dict[str, int]:
        """Webhook for Alertmanager. It repeats and retries, so the same alert must never open a second incident."""
        if not settings.alert_token:
            raise HTTPException(503, "Set ALERT_TOKEN to accept alerts")
        if not hmac.compare_digest(authorization.encode(), f"Bearer {settings.alert_token}".encode()):
            raise HTTPException(401, "Wrong or missing token")
        opened = 0
        with psycopg.connect(settings.database_url, autocommit=True) as conn:
            for alert in message.alerts:
                started = int(alert.startsAt.timestamp())
                key = f"{alert.fingerprint}:{started}"
                if alert.status == "resolved":
                    resolve_alert(conn, key, int(alert.endsAt.timestamp()) if alert.endsAt else started)
                else:
                    title = alert.annotations.get("summary") or alert.labels.get("alertname") or "Alert"
                    opened += add_alert(conn, key, title[:200], started)
        return {"opened": opened}

    @app.get("/api/stream")
    async def stream(request: Request) -> StreamingResponse:
        headers = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
        return StreamingResponse(request.app.state.live.events(), media_type="text/event-stream", headers=headers)

    @app.get("/healthz")
    def health(db: Database) -> dict[str, str]:
        db.execute("SELECT 1")
        return {"status": "ok"}

    @app.get("/metrics")
    def metrics() -> Response:
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    if WEB.is_dir():
        app.mount("/", StaticFiles(directory=WEB, html=True), name="web")
    return app
