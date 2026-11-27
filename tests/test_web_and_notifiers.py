from decimal import Decimal

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from price_watcher.config import Settings, YamlAppConfig
from price_watcher.engine import PriceWatchEngine
from price_watcher.notifier import Notifier
from price_watcher.storage import Storage
from price_watcher.telegram_bot import TelegramBotRunner, parse_buscar_command, parse_url_command
from price_watcher.web.app import create_app


def test_telegram_command_parsers():
    w_search = parse_buscar_command(
        "2999,90 | PlayStation 5 Slim | ean=0711719577294 | min=2000 | excluir=capa, usado"
    )
    assert w_search.target_price == Decimal("2999.90")
    assert w_search.ean == "0711719577294"
    assert w_search.min_price == Decimal("2000.00")
    assert w_search.exclude_keywords == ["capa", "usado"]

    w_url = parse_url_command("350 https://www.kabum.com.br/produto/380745 SSD NV2 1TB")
    assert w_url.target_price == Decimal("350.00")
    assert w_url.name == "SSD NV2 1TB"


@pytest.mark.asyncio
async def test_telegram_bot_handle_commands(tmp_path):
    settings = Settings(pw_db_path=str(tmp_path / "bot.db"), searxng_enabled=False)
    storage = Storage(settings.pw_db_path)
    engine = PriceWatchEngine(settings, YamlAppConfig(), storage)
    bot = TelegramBotRunner(settings, storage, engine)

    async with httpx.AsyncClient() as client:
        r1 = await bot.handle_command("/buscar 2999 | PS5 Slim | min=2200", client)
        assert "Busca #1 criada" in r1

        r2 = await bot.handle_command("/listar", client)
        assert "PS5 Slim" in r2

        r3 = await bot.handle_command("/pausar 1", client)
        assert "Pausado" in r3

        r4 = await bot.handle_command("/remover 1", client)
        assert "removido" in r4


@pytest.mark.asyncio
@respx.mock
async def test_multi_channel_notifier():
    settings = Settings(
        telegram_bot_token="tok",
        telegram_chat_id="123",
        ntfy_url="https://ntfy.sh",
        ntfy_topic="price-watcher-br-test",
        discord_webhook_url="https://discord.com/api/webhooks/1/abc",
    )
    respx.post("https://api.telegram.org/bottok/sendMessage").mock(
        return_value=httpx.Response(200, json={"ok": True})
    )
    respx.post("https://ntfy.sh/price-watcher-br-test").mock(return_value=httpx.Response(200))
    respx.post("https://discord.com/api/webhooks/1/abc").mock(return_value=httpx.Response(204))

    notifier = Notifier(settings)
    async with httpx.AsyncClient() as client:
        res = await notifier.send(client, "Oferta encontrada!", click_url="https://loja.com.br/p")

    assert res == {"telegram": True, "ntfy": True, "discord": True}


def test_web_app_crud_and_dashboard(tmp_path):
    settings = Settings(
        pw_db_path=str(tmp_path / "web.db"),
        pw_scheduler_enabled=False,
        telegram_bot_polling=False,
    )
    app = create_app(settings=settings, yaml_config=YamlAppConfig(), start_background=False)

    with TestClient(app) as client:
        html_resp = client.get("/")
        assert html_resp.status_code == 200
        assert "Price Watcher BR" in html_resp.text

        health = client.get("/api/health")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"

        created = client.post(
            "/api/watches",
            json={
                "name": "Monitor 27 144Hz",
                "mode": "search",
                "query_or_url": "Monitor LG UltraGear 27 144Hz",
                "target_price": 999.90,
                "min_price": 600.00,
                "exclude_keywords": ["suporte", "cabo"],
            },
        )
        assert created.status_code == 201
        wid = created.json()["id"]

        listed = client.get("/api/watches")
        assert listed.status_code == 200
        assert len(listed.json()) == 1

        paused = client.patch(f"/api/watches/{wid}", json={"enabled": False})
        assert paused.status_code == 200
        assert paused.json()["enabled"] is False

        deleted = client.delete(f"/api/watches/{wid}")
        assert deleted.status_code == 200
        assert deleted.json() == {"deleted": True}


@pytest.mark.asyncio
@respx.mock
async def test_telegram_process_update_auth_and_whitespace(tmp_path, caplog):
    settings = Settings(
        pw_db_path=str(tmp_path / "bot2.db"),
        searxng_enabled=False,
        telegram_bot_token="  tok123  ",
        telegram_chat_id="  999888  ",
    )
    assert settings.telegram_bot_token == "tok123"
    assert settings.telegram_chat_id == "999888"

    storage = Storage(settings.pw_db_path)
    engine = PriceWatchEngine(settings, YamlAppConfig(), storage)
    bot = TelegramBotRunner(settings, storage, engine)
    base_url = "https://api.telegram.org/bottok123"

    send_route = respx.post(f"{base_url}/sendMessage").mock(
        return_value=httpx.Response(200, json={"ok": True})
    )

    async with httpx.AsyncClient() as client:
        with caplog.at_level("WARNING"):
            ok_unauth = await bot.process_update(
                {"update_id": 10, "message": {"chat": {"id": 111222}, "text": "/start"}},
                client,
                base_url,
            )
        assert ok_unauth is False
        assert "chat_id=111222" in caplog.text
        assert send_route.call_count == 0

        ok_auth = await bot.process_update(
            {"update_id": 11, "message": {"chat": {"id": 999888}, "text": "/start"}},
            client,
            base_url,
        )
        assert ok_auth is True
        assert send_route.call_count == 1

