from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from price_watcher.config import Settings, YamlAppConfig, load_yaml_config
from price_watcher.engine import PriceWatchEngine
from price_watcher.notifier import Notifier
from price_watcher.providers.base import build_http_client
from price_watcher.scheduler import WatchScheduler
from price_watcher.storage import Storage
from price_watcher.telegram_bot import TelegramBotRunner
from price_watcher.models import WatchCreate

logger = logging.getLogger(__name__)
TEMPLATES_DIR = Path(__file__).parent / "templates"


class ToggleWatchPayload(BaseModel):
    enabled: bool


class ToggleDiscoveredUrlPayload(BaseModel):
    enabled: Optional[bool] = None
    pinned: Optional[bool] = None


def create_app(
    settings: Optional[Settings] = None,
    yaml_config: Optional[YamlAppConfig] = None,
    start_background: bool = True,
) -> FastAPI:
    app_settings = settings or Settings()
    app_yaml = yaml_config or load_yaml_config(
        app_settings.pw_config_path, create_if_missing=True
    )
    storage = Storage(app_settings.pw_db_path)
    storage.seed_watches_from_config(app_yaml.watches)
    notifier = Notifier(app_settings)
    engine = PriceWatchEngine(app_settings, app_yaml, storage, notifier=notifier)
    scheduler = WatchScheduler(app_settings, storage, engine)
    bot = TelegramBotRunner(app_settings, storage, engine)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if start_background:
            scheduler.start()
            bot.start()
        yield
        if start_background:
            await scheduler.stop()
            await bot.stop()

    app = FastAPI(title="Price Watcher BR", version="0.1.0", lifespan=lifespan)
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

    app.state.settings = app_settings
    app.state.yaml_config = app_yaml
    app.state.storage = storage
    app.state.engine = engine
    app.state.notifier = notifier

    @app.get("/", response_class=HTMLResponse)
    async def index(request: Request):
        return templates.TemplateResponse(request, "index.html", {})

    @app.get("/api/health")
    async def api_health() -> dict[str, Any]:
        watches = storage.list_watches()
        active_watches = [w for w in watches if w.enabled]
        below_target = [
            w for w in active_watches if w.last_price is not None and w.last_price <= w.target_price
        ]
        domain_health = [d.model_dump(mode="json") for d in storage.list_domain_health()]
        return {
            "status": "ok",
            "watches_total": len(watches),
            "watches_active": len(active_watches),
            "below_target": len(below_target),
            "providers": {
                "searxng_enabled": app_settings.searxng_enabled,
                "searxng_url": app_settings.searxng_url,
                "ml_api_configured": app_settings.ml_configured,
                "catalog_stores_enabled": len([s for s in app_yaml.catalog_stores if s.enabled]),
            },
            "notifiers": notifier.configured_channels,
            "domain_health": domain_health,
        }

    @app.get("/api/watches")
    async def api_list_watches() -> list[dict[str, Any]]:
        return [w.model_dump(mode="json") for w in storage.list_watches()]

    @app.post("/api/watches", status_code=201)
    async def api_create_watch(payload: WatchCreate) -> dict[str, Any]:
        created = storage.create_watch(payload)
        return created.model_dump(mode="json")

    @app.patch("/api/watches/{watch_id}")
    async def api_toggle_watch(watch_id: int, payload: ToggleWatchPayload) -> dict[str, Any]:
        updated = storage.set_watch_enabled(watch_id, payload.enabled)
        if not updated:
            raise HTTPException(status_code=404, detail="Watch não encontrado")
        return updated.model_dump(mode="json")

    @app.delete("/api/watches/{watch_id}")
    async def api_delete_watch(watch_id: int) -> dict[str, bool]:
        if not storage.delete_watch(watch_id):
            raise HTTPException(status_code=404, detail="Watch não encontrado")
        return {"deleted": True}

    @app.post("/api/watches/{watch_id}/check")
    async def api_check_watch(watch_id: int, discover: bool = False) -> dict[str, Any]:
        watch = storage.get_watch(watch_id)
        if not watch:
            raise HTTPException(status_code=404, detail="Watch não encontrado")
        summary = await engine.check_watch(
            watch, force_discovery=discover, respect_backoff=False
        )
        return {
            "watch_id": summary.watch_id,
            "status": summary.status.value,
            "offers_count": summary.offers_count,
            "discovered_count": summary.discovered_count,
            "alert_sent": summary.alert_sent,
            "best_offer": summary.best_offer.model_dump(mode="json") if summary.best_offer else None,
            "errors": summary.errors,
        }

    @app.get("/api/watches/{watch_id}/history")
    async def api_watch_history(watch_id: int, limit: int = 30) -> list[dict[str, Any]]:
        if not storage.get_watch(watch_id):
            raise HTTPException(status_code=404, detail="Watch não encontrado")
        return [s.model_dump(mode="json") for s in storage.list_snapshots(watch_id, limit=limit)]

    @app.get("/api/watches/{watch_id}/urls")
    async def api_watch_discovered_urls(watch_id: int) -> list[dict[str, Any]]:
        if not storage.get_watch(watch_id):
            raise HTTPException(status_code=404, detail="Watch não encontrado")
        return [u.model_dump(mode="json") for u in storage.list_discovered_urls(watch_id)]

    @app.patch("/api/discovered-urls/{discovered_id}")
    async def api_toggle_discovered_url(
        discovered_id: int, payload: ToggleDiscoveredUrlPayload
    ) -> dict[str, Any]:
        updated = storage.toggle_discovered_url(
            discovered_id, enabled=payload.enabled, pinned=payload.pinned
        )
        if not updated:
            raise HTTPException(status_code=404, detail="URL descoberta não encontrada")
        return updated.model_dump(mode="json")

    @app.post("/api/notify/test")
    async def api_test_notification() -> dict[str, Any]:
        if not notifier.configured_channels:
            return {
                "ok": False,
                "channels": {},
                "detail": "Nenhum canal configurado no .env (Telegram, ntfy ou Discord).",
            }
        async with build_http_client(app_settings.pw_http_timeout_seconds) as client:
            results = await notifier.send(
                client,
                message="✅ Teste de notificação do Price Watcher BR rodando no seu CasaOS!",
                title="Price Watcher BR — Teste",
            )
        return {"ok": any(results.values()), "channels": results}

    return app
