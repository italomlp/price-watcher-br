from decimal import Decimal

import httpx
import pytest
import respx

from price_watcher.config import Settings, YamlAppConfig
from price_watcher.engine import PriceWatchEngine
from price_watcher.evaluator import AlertEvaluator
from price_watcher.models import CheckStatus, Offer, WatchCreate, WatchMode
from price_watcher.storage import Storage


def test_alert_deduplication_and_lower_price_override(tmp_path):
    storage = Storage(tmp_path / "test.db")
    watch = storage.create_watch(
        WatchCreate(
            name="RTX 4070 Super",
            mode=WatchMode.SEARCH,
            query_or_url="RTX 4070 Super",
            target_price=Decimal("3900.00"),
            cooldown_hours=12,
        )
    )
    evaluator = AlertEvaluator(storage)

    offer1 = Offer(
        title="RTX 4070 Super 12GB",
        price=Decimal("3850.00"),
        store="kabum.com.br",
        url="https://www.kabum.com.br/produto/1",
    )
    d1 = evaluator.evaluate(watch, [offer1])
    assert d1.should_alert is True
    assert d1.message is not None and "R$ 3.850,00" in d1.message

    storage.record_alert(
        watch.id, "price_target", d1.message, price=offer1.price, store=offer1.store, url=offer1.url
    )

    # Mesmo preço dentro do cooldown -> não envia spam
    d2 = evaluator.evaluate(watch, [offer1])
    assert d2.should_alert is False
    assert d2.reason == "cooldown_ativo"

    # Preço caiu ainda mais -> dispara novo alerta imediatamente mesmo dentro do cooldown
    offer_cheaper = offer1.model_copy(update={"price": Decimal("3699.00")})
    d3 = evaluator.evaluate(watch, [offer_cheaper])
    assert d3.should_alert is True
    assert d3.best_offer is not None and d3.best_offer.price == Decimal("3699.00")


@pytest.mark.asyncio
@respx.mock
async def test_engine_search_discovery_and_direct_url_tracking(tmp_path):
    storage = Storage(tmp_path / "engine.db")
    settings = Settings(
        pw_db_path=str(tmp_path / "engine.db"),
        searxng_url="http://searxng:8080",
        searxng_enabled=True,
        telegram_bot_token="123:abc",
        telegram_chat_id="999",
    )
    yaml_cfg = YamlAppConfig(catalog_stores=[])
    engine = PriceWatchEngine(settings, yaml_cfg, storage)

    watch = storage.create_watch(
        WatchCreate(
            name="SSD 1TB",
            mode=WatchMode.SEARCH,
            query_or_url="SSD Kingston NV2 1TB",
            target_price=Decimal("350.00"),
            min_price=Decimal("200.00"),
        )
    )

    respx.get("http://searxng:8080/search").mock(
        return_value=httpx.Response(
            200,
            json={
                "results": [
                    {
                        "url": "https://www.kabum.com.br/produto/380745/ssd-1tb",
                        "title": "SSD Kingston NV2 1TB",
                        "content": "Confira o preço",
                    }
                ]
            },
        )
    )
    respx.get("https://www.kabum.com.br/produto/380745/ssd-1tb").mock(
        return_value=httpx.Response(
            200,
            text="""
            <html><head>
              <script type="application/ld+json">
              {"@type": "Product", "name": "SSD Kingston NV2 1TB",
               "offers": {"@type": "Offer", "price": "319.90", "availability": "InStock"}}
              </script>
            </head><body></body></html>
            """,
        )
    )
    tg_route = respx.post("https://api.telegram.org/bot123:abc/sendMessage").mock(
        return_value=httpx.Response(200, json={"ok": True})
    )

    summary = await engine.check_watch(watch)
    assert summary.status == CheckStatus.OK
    assert summary.discovered_count == 1
    assert summary.best_offer is not None
    assert summary.best_offer.price == Decimal("319.90")
    assert summary.alert_sent is True
    assert tg_route.call_count == 1

    # URL descoberta foi salva no banco
    discovered = storage.list_discovered_urls(watch.id)
    assert len(discovered) == 1
    assert discovered[0].last_price == Decimal("319.90")


@pytest.mark.asyncio
@respx.mock
async def test_engine_rediscovery_prunes_stale_urls_and_snippet_fallback(tmp_path):
    storage = Storage(tmp_path / "engine2.db")
    settings = Settings(
        pw_db_path=str(tmp_path / "engine2.db"),
        searxng_url="http://searxng:8080",
        searxng_enabled=True,
    )
    engine = PriceWatchEngine(settings, YamlAppConfig(catalog_stores=[]), storage)

    watch = storage.create_watch(
        WatchCreate(
            name="Air Fryer KAF16A",
            mode=WatchMode.SEARCH,
            query_or_url="kitchen art KAF16A",
            target_price=Decimal("410.00"),
        )
    )
    # Simula lixo antigo salvo antes da melhoria
    storage.upsert_discovered_url(
        watch.id, "https://support.google.com/googleplay/answer/2479637", title="Support Google"
    )
    pinned = storage.upsert_discovered_url(
        watch.id, "https://www.lojapinada.com.br/kaf16a", title="Loja Pinada"
    )
    storage.toggle_discovered_url(pinned.id, pinned=True)

    respx.get("http://searxng:8080/search").mock(
        return_value=httpx.Response(
            200,
            json={
                "results": [
                    {
                        "url": "https://www.mercadolivre.com.br/air-fryer-kitchen-art-kaf16a/p/MLB47063674",
                        "title": "Air Fryer Kitchen Art 16L KAF16A",
                        "content": "Oferta R$ 399,90 no Pix",
                    }
                ]
            },
        )
    )
    respx.get("https://www.mercadolivre.com.br/air-fryer-kitchen-art-kaf16a/p/MLB47063674").mock(
        return_value=httpx.Response(403, text="Access denied")
    )
    respx.get("https://www.lojapinada.com.br/kaf16a").mock(
        return_value=httpx.Response(403, text="Access denied")
    )

    summary = await engine.check_watch(watch, force_discovery=True, respect_backoff=False)
    assert summary.status == CheckStatus.OK
    assert summary.best_offer is not None
    assert summary.best_offer.price == Decimal("399.90")
    assert summary.best_offer.is_snippet_hint is True

    urls = [u.url for u in storage.list_discovered_urls(watch.id)]
    assert "https://support.google.com/googleplay/answer/2479637" not in urls
    assert "https://www.lojapinada.com.br/kaf16a" in urls
    assert "https://www.mercadolivre.com.br/air-fryer-kitchen-art-kaf16a/p/MLB47063674" in urls


@pytest.mark.asyncio
@respx.mock
async def test_engine_disables_mismatched_and_oos_urls_and_drops_stale_snippet(tmp_path):
    storage = Storage(tmp_path / "engine_diapers.db")
    settings = Settings(
        pw_db_path=str(tmp_path / "engine_diapers.db"),
        searxng_url="http://searxng:8080",
        searxng_enabled=True,
    )
    engine = PriceWatchEngine(settings, YamlAppConfig(catalog_stores=[]), storage)

    watch = storage.create_watch(
        WatchCreate(
            name="Pom Pom XXG 50",
            mode=WatchMode.SEARCH,
            query_or_url="Pom Pom XXG 50",
            target_price=Decimal("65.00"),
        )
    )

    # URL antiga salva com variante errada (30 unidades) -> deve ser desabilitada antes mesmo do fetch
    old_wrong = storage.upsert_discovered_url(
        watch.id,
        "https://www.drogasil.com.br/fralda-pom-pom-xxg-30-unidades",
        title="Fralda Pom Pom Protek XXG 30 Unidades",
    )
    # URL fixada manualmente -> nunca deve ser desabilitada automaticamente
    pinned_oos = storage.upsert_discovered_url(
        watch.id,
        "https://www.lojapinada.com.br/fralda-pom-pom-xxg-50",
        title="Fralda Pom Pom Protek XXG 50 Unidades",
    )
    storage.toggle_discovered_url(pinned_oos.id, pinned=True)

    # SearXNG retorna duas URLs aparentando ser 50 unidades com preço no snippet:
    # 1) Uma que ao abrir o HTML real está ESGOTADA (snippet dela NÃO pode vencer!)
    # 2) Uma que ao abrir o HTML real é 18 unidades (título no snippet era genérico)
    respx.get("http://searxng:8080/search").mock(
        return_value=httpx.Response(
            200,
            json={
                "results": [
                    {
                        "url": "https://www.farmaciaa.com.br/fralda-pom-pom-xxg-50-unidades",
                        "title": "Fralda Pom Pom Protek XXG 50 Unidades",
                        "content": "Por R$ 55,00",
                    },
                    {
                        "url": "https://www.farmaciab.com.br/fralda-pom-pom-xxg-50-unidades",
                        "title": "Fralda Pom Pom Protek XXG 50 Unidades",
                        "content": "Por R$ 29,90",
                    },
                ]
            },
        )
    )
    route_old_wrong = respx.get("https://www.drogasil.com.br/fralda-pom-pom-xxg-30-unidades").mock(
        return_value=httpx.Response(200, text="<html></html>")
    )
    respx.get("https://www.lojapinada.com.br/fralda-pom-pom-xxg-50").mock(
        return_value=httpx.Response(
            200,
            text="""
            <html><head>
              <script type="application/ld+json">
              {"@type": "Product", "name": "Fralda Pom Pom Protek XXG 50 Unidades",
               "offers": {"@type": "Offer", "price": "61.90", "availability": "https://schema.org/OutOfStock"}}
              </script>
            </head><body></body></html>
            """,
        )
    )
    respx.get("https://www.farmaciaa.com.br/fralda-pom-pom-xxg-50-unidades").mock(
        return_value=httpx.Response(
            200,
            text="""
            <html><head><title>Fralda Pom Pom Protek XXG 50 Unidades</title></head>
            <body><div id="availability">Produto esgotado no momento</div></body></html>
            """,
        )
    )
    respx.get("https://www.farmaciab.com.br/fralda-pom-pom-xxg-50-unidades").mock(
        return_value=httpx.Response(
            200,
            text="""
            <html><head>
              <script type="application/ld+json">
              {"@type": "Product", "name": "Fralda Pom Pom Protek XXG 18 Unidades",
               "offers": {"@type": "Offer", "price": "29.90", "availability": "https://schema.org/InStock"}}
              </script>
            </head><body></body></html>
            """,
        )
    )

    summary = await engine.check_watch(watch, force_discovery=False, respect_backoff=False)
    assert summary.status == CheckStatus.OUT_OF_STOCK
    assert summary.best_offer is None
    assert summary.alert_sent is False
    # A URL antiga de 30 unidades não deveria nem ter sido acessada
    assert route_old_wrong.call_count == 0

    urls_by_url = {u.url: u for u in storage.list_discovered_urls(watch.id)}
    assert urls_by_url[old_wrong.url].enabled is False
    assert urls_by_url["https://www.farmaciaa.com.br/fralda-pom-pom-xxg-50-unidades"].enabled is False
    assert urls_by_url["https://www.farmaciaa.com.br/fralda-pom-pom-xxg-50-unidades"].last_status == CheckStatus.OUT_OF_STOCK
    assert urls_by_url["https://www.farmaciaa.com.br/fralda-pom-pom-xxg-50-unidades"].last_price is None
    assert urls_by_url["https://www.farmaciab.com.br/fralda-pom-pom-xxg-50-unidades"].enabled is False
    # URL fixada continua habilitada aguardando reposição
    assert urls_by_url[pinned_oos.url].enabled is True
    assert urls_by_url[pinned_oos.url].last_status == CheckStatus.OUT_OF_STOCK

