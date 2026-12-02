from decimal import Decimal

import httpx
import pytest
import respx

from price_watcher.config import Settings
from price_watcher.models import CatalogPlatform, CatalogStoreConfig, CheckStatus
from price_watcher.providers.direct_url import DirectUrlProvider
from price_watcher.providers.mercadolivre_api import ML_SEARCH_URL, MercadoLivreApiProvider
from price_watcher.providers.platform_catalogs import PlatformCatalogProvider
from price_watcher.providers.searxng_discovery import SearXNGDiscoveryProvider
from price_watcher.storage import Storage


@pytest.mark.asyncio
@respx.mock
async def test_searxng_discovery_filters_non_product_and_extracts_snippet():
    respx.get("http://searxng:8080/search").mock(
        return_value=httpx.Response(
            200,
            json={
                "results": [
                    {
                        "url": "https://www.youtube.com/watch?v=123",
                        "title": "Review PS5 Slim",
                        "content": "Vale a pena?",
                    },
                    {
                        "url": "https://www.kabum.com.br/busca/ps5-slim",
                        "title": "Busca PS5",
                        "content": "Resultados",
                    },
                    {
                        "url": "https://www.kabum.com.br/produto/500001/ps5-slim-digital",
                        "title": "Console PlayStation 5 Slim Digital 1TB",
                        "content": "Compre agora por R$ 2.899,90 no Pix na KaBuM!",
                    },
                    {
                        "url": "https://www.amazon.com.br/dp/B0CL5KNB9M",
                        "title": "PlayStation 5 Slim Edição Digital",
                        "content": "Entrega grátis Prime.",
                    },
                ]
            },
        )
    )

    provider = SearXNGDiscoveryProvider(
        "http://searxng:8080", priority_domains=["kabum.com.br", "amazon.com.br"]
    )
    async with httpx.AsyncClient() as client:
        res = await provider.discover(client, "PlayStation 5 Slim")

    assert res.status == CheckStatus.OK
    urls = [u for u, _ in res.discovered_urls]
    assert "https://www.kabum.com.br/produto/500001/ps5-slim-digital" in urls
    assert "https://www.amazon.com.br/dp/B0CL5KNB9M" in urls
    assert all("youtube.com" not in u for u in urls)
    assert all("/busca/" not in u for u in urls)
    assert len(res.offers) == 1
    assert res.offers[0].price == Decimal("2899.90")
    assert res.offers[0].is_snippet_hint is True


@pytest.mark.asyncio
@respx.mock
async def test_platform_catalogs_vtex_ean_shopify_and_woocommerce(tmp_path):
    storage = Storage(tmp_path / "test.db")
    stores = [
        CatalogStoreConfig(
            name="Carrefour", platform=CatalogPlatform.VTEX, base_url="https://www.carrefour.com.br"
        ),
        CatalogStoreConfig(
            name="LojaShopify", platform=CatalogPlatform.SHOPIFY, base_url="https://lojashopify.com.br"
        ),
        CatalogStoreConfig(
            name="LojaWoo", platform=CatalogPlatform.WOOCOMMERCE, base_url="https://lojawoo.com.br"
        ),
    ]

    respx.get("https://www.carrefour.com.br/api/catalog_system/pub/products/search").mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "productName": "Console PS5 Slim Digital 1TB",
                    "link": "https://www.carrefour.com.br/ps5-slim/p",
                    "items": [
                        {
                            "sellers": [
                                {
                                    "commertialOffer": {
                                        "Price": 2949.90,
                                        "AvailableQuantity": 5,
                                        "IsAvailable": True,
                                    }
                                }
                            ]
                        }
                    ],
                }
            ],
        )
    )
    respx.get("https://lojashopify.com.br/search/suggest.json").mock(
        return_value=httpx.Response(
            200,
            json={
                "resources": {
                    "results": {
                        "products": [
                            {
                                "title": "PS5 Slim 1TB",
                                "price": "3199.00",
                                "url": "/products/ps5-slim",
                                "available": True,
                            }
                        ]
                    }
                }
            },
        )
    )
    respx.get("https://lojawoo.com.br/wp-json/wc/store/v1/products").mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "name": "PlayStation 5 Slim 1TB",
                    "permalink": "https://lojawoo.com.br/produto/ps5-slim/",
                    "is_in_stock": True,
                    "prices": {"sale_price": "299900", "currency_minor_unit": 2},
                }
            ],
        )
    )

    provider = PlatformCatalogProvider(storage, stores)
    async with httpx.AsyncClient() as client:
        results = await provider.search_all(client, "PS5 Slim", ean="0711719577294")

    assert len(results) == 3
    prices = [r.offers[0].price for r in results]
    assert prices == [Decimal("2949.90"), Decimal("3199.00"), Decimal("2999.00")]


@pytest.mark.asyncio
@respx.mock
async def test_mercadolivre_api_provider(tmp_path):
    storage = Storage(tmp_path / "test.db")
    settings = Settings(ml_access_token="fake-token")
    respx.get(ML_SEARCH_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "Console PlayStation 5 Slim Digital 1TB Sony",
                        "price": 2899.0,
                        "permalink": "https://produto.mercadolivre.com.br/MLB-123",
                        "available_quantity": 10,
                    }
                ]
            },
        )
    )

    provider = MercadoLivreApiProvider(settings, storage)
    async with httpx.AsyncClient() as client:
        res = await provider.search(client, "PlayStation 5 Slim")

    assert res.status == CheckStatus.OK
    assert len(res.offers) == 1
    assert res.offers[0].price == Decimal("2899.00")
    assert res.offers[0].store == "Mercado Livre"


@pytest.mark.asyncio
@respx.mock
async def test_direct_url_handles_429_and_enforces_backoff(tmp_path):
    storage = Storage(tmp_path / "test.db")
    provider = DirectUrlProvider(storage, domain_selectors={})

    route = respx.get("https://www.shopee.com.br/produto-teste").mock(
        return_value=httpx.Response(429, text="Too Many Requests")
    )

    async with httpx.AsyncClient() as client:
        first = await provider.fetch_url(client, "https://www.shopee.com.br/produto-teste")
        assert first.status == CheckStatus.BLOCKED
        assert route.call_count == 1

        # Segunda tentativa dentro da janela de backoff NÃO deve fazer nova requisição HTTP
        second = await provider.fetch_url(client, "https://www.shopee.com.br/produto-teste")
        assert second.status == CheckStatus.BLOCKED
        assert "backoff" in (second.error_message or "").lower()
        assert route.call_count == 1


@pytest.mark.asyncio
@respx.mock
async def test_searxng_rejects_irrelevant_and_non_product_urls_with_mlb_code():
    respx.get("http://searxng:8080/search").mock(
        return_value=httpx.Response(
            200,
            json={
                "results": [
                    {
                        "url": "https://www.amazon.com.br/dp/B000MLB01",
                        "title": "47 Boné MLB unissex adulto cor alternativa Clean Up",
                        "content": "Boné beisebol MLB por R$ 199,90",
                    },
                    {
                        "url": "https://lista.mercadolivre.com.br/=mlb",
                        "title": "=mlb | Mercado Livre",
                        "content": "Resultados de busca",
                    },
                    {
                        "url": "https://produto.mercadolivre.com.br/",
                        "title": "Mercado Libre",
                        "content": "Compre online",
                    },
                    {
                        "url": "https://uolhost.uol.com.br/certificado-ssl",
                        "title": "Certificado SSL: Compre e Tenha um Site Seguro",
                        "content": "R$ 99,00",
                    },
                    {
                        "url": "https://suporte.contabilizei.com.br/hc/pt-br/articles/123",
                        "title": "Como criar uma procuração eletrônica para a Contabilizei?",
                        "content": "Ajuda",
                    },
                    {
                        "url": "https://support.google.com/googleplay/answer/2479637",
                        "title": "Demander un remboursement sur Google Play",
                        "content": "Support",
                    },
                    {
                        "url": "https://www.mercadolivre.com.br/air-fryer-kitchen-art-16l-kaf16a/p/MLB47063674",
                        "title": "Air Fryer Kitchen Art 16l 4 Em 1 Espeto Rotisserie Kaf16a",
                        "content": "Compre por R$ 399,90 em até 10x sem juros",
                    },
                    {
                        "url": "https://www.magazineluiza.com.br/air-fryer-kitchen-art-kaf16a-16l/p/123456/",
                        "title": "Fritadeira Air Fryer Kitchen Art KAF16A 16L",
                        "content": "Por R$ 409,00 no Pix",
                    },
                ]
            },
        )
    )

    provider = SearXNGDiscoveryProvider(
        "http://searxng:8080",
        priority_domains=["mercadolivre.com.br", "magazineluiza.com.br", "amazon.com.br"],
    )
    async with httpx.AsyncClient() as client:
        res = await provider.discover(client, "kitchen art KAF16A", ean="MLB47063674")

    assert res.status == CheckStatus.OK
    urls = [u for u, _ in res.discovered_urls]
    assert len(urls) == 2
    assert "https://www.mercadolivre.com.br/air-fryer-kitchen-art-16l-kaf16a/p/MLB47063674" in urls
    assert "https://www.magazineluiza.com.br/air-fryer-kitchen-art-kaf16a-16l/p/123456/" in urls
    assert len(res.offers) == 2
    assert min(o.price for o in res.offers) == Decimal("399.90")


@pytest.mark.asyncio
@respx.mock
async def test_vtex_ignores_non_numeric_ean_and_respects_backoff(tmp_path):
    storage = Storage(tmp_path / "vtex.db")
    stores = [
        CatalogStoreConfig(
            name="Fast Shop", platform=CatalogPlatform.VTEX, base_url="https://www.fastshop.com.br"
        )
    ]

    route = respx.get("https://www.fastshop.com.br/api/catalog_system/pub/products/search").mock(
        return_value=httpx.Response(503, text="Service Unavailable")
    )

    provider = PlatformCatalogProvider(storage, stores)
    async with httpx.AsyncClient() as client:
        first = await provider.search_all(client, "kitchen art KAF16A", ean="MLB47063674")
        assert len(first) == 1
        assert route.call_count == 1
        # Não deve usar alternateIds_Ean para códigos não numéricos
        assert "ft=kitchen" in str(route.calls[0].request.url)

        # Segunda chamada respeitando backoff não deve bater na Fast Shop novamente
        second = await provider.search_all(
            client, "kitchen art KAF16A", ean="MLB47063674", respect_backoff=True
        )
        assert second == []
        assert route.call_count == 1


@pytest.mark.asyncio
@respx.mock
async def test_searxng_diversifies_domains_and_respects_higher_limit():
    # 5 resultados do mesmo domínio + 2 de outro domínio -> deve limitar em 3 por domínio
    results = [
        {
            "url": f"https://www.mercadolivre.com.br/air-fryer-kaf16a-{i}/p/MLB1000{i}",
            "title": f"Air Fryer Kitchen Art KAF16A oferta {i}",
            "content": f"Por R$ {400 + i},00",
        }
        for i in range(5)
    ] + [
        {
            "url": f"https://www.magazineluiza.com.br/air-fryer-kaf16a-{i}/p/2000{i}/",
            "title": f"Air Fryer Kitchen Art KAF16A Magalu {i}",
            "content": f"Por R$ {410 + i},00",
        }
        for i in range(2)
    ]
    respx.get("http://searxng:8080/search").mock(
        return_value=httpx.Response(200, json={"results": results})
    )

    provider = SearXNGDiscoveryProvider(
        "http://searxng:8080",
        priority_domains=["mercadolivre.com.br", "magazineluiza.com.br"],
    )
    assert provider.max_urls == 15
    assert Settings().pw_max_discovered_urls_per_watch == 15

    async with httpx.AsyncClient() as client:
        res = await provider.discover(client, "kitchen art KAF16A")

    urls = [u for u, _ in res.discovered_urls]
    ml_urls = [u for u in urls if "mercadolivre.com.br" in u]
    magalu_urls = [u for u in urls if "magazineluiza.com.br" in u]
    assert len(ml_urls) == 3
    assert len(magalu_urls) == 2


@pytest.mark.asyncio
@respx.mock
async def test_searxng_rejects_wrong_pack_counts_kits_and_out_of_stock_snippets():
    respx.get("http://searxng:8080/search").mock(
        return_value=httpx.Response(
            200,
            json={
                "results": [
                    {
                        "url": "https://www.drogasil.com.br/fralda-pom-pom-xxg-30-unidades.html",
                        "title": "Fralda Pom Pom Protek XXG 30 Unidades",
                        "content": "Por R$ 50,00 em oferta",
                    },
                    {
                        "url": "https://www.drogaraia.com.br/fralda-pom-pom-xxg-18-unidades.html",
                        "title": "Fralda Pom Pom Protek XXG 18 Unidades",
                        "content": "Por R$ 28,90",
                    },
                    {
                        "url": "https://www.amazon.com.br/Kit-2-Fraldas-Pom-Pom-XXG-50/dp/B09KIT0001",
                        "title": "Kit 2 Pacotes Fralda Pom Pom Protek XXG 50 Unidades",
                        "content": "Por R$ 119,90",
                    },
                    {
                        "url": "https://www.paguemenos.com.br/fralda-pom-pom-xxg-50-unidades/p",
                        "title": "Fralda Pom Pom Protek XXG 50 Unidades",
                        "content": "Produto indisponível no momento — R$ 58,90",
                    },
                    {
                        "url": "https://www.amazon.com.br/Fralda-Pom-Pom-XXG-50-Unidades/dp/B09OK00001",
                        "title": "Fralda Pom Pom Protek Proteção de Mãe XXG 50 Unidades",
                        "content": "Compre por R$ 64,90 com entrega rápida",
                    },
                ]
            },
        )
    )

    provider = SearXNGDiscoveryProvider(
        "http://searxng:8080",
        priority_domains=["amazon.com.br"],
    )
    async with httpx.AsyncClient() as client:
        res = await provider.discover(client, "Pom Pom XXG 50")

    assert res.status == CheckStatus.OK
    urls = [u for u, _ in res.discovered_urls]
    assert urls == ["https://www.amazon.com.br/Fralda-Pom-Pom-XXG-50-Unidades/dp/B09OK00001"]
    assert len(res.offers) == 1
    assert res.offers[0].price == Decimal("64.90")


@pytest.mark.asyncio
@respx.mock
async def test_vtex_emits_separate_offers_per_sku_and_direct_url_detects_priceless_oos(tmp_path):
    storage = Storage(tmp_path / "vtex_sku.db")
    stores = [
        CatalogStoreConfig(
            name="Carrefour", platform=CatalogPlatform.VTEX, base_url="https://www.carrefour.com.br"
        )
    ]
    respx.get("https://www.carrefour.com.br/api/catalog_system/pub/products/search").mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "productName": "Fralda Pom Pom Protek",
                    "link": "https://www.carrefour.com.br/fralda-pom-pom-protek/p",
                    "items": [
                        {
                            "nameComplete": "Fralda Pom Pom Protek XXG 18 Unidades",
                            "sellers": [
                                {"commertialOffer": {"Price": 27.90, "AvailableQuantity": 5, "IsAvailable": True}}
                            ],
                        },
                        {
                            "nameComplete": "Fralda Pom Pom Protek XXG 50 Unidades",
                            "sellers": [
                                {"commertialOffer": {"Price": 64.90, "AvailableQuantity": 3, "IsAvailable": True}}
                            ],
                        },
                        {
                            "nameComplete": "Fralda Pom Pom Protek XXG 30 Unidades",
                            "sellers": [
                                {"commertialOffer": {"Price": 42.90, "AvailableQuantity": 0, "IsAvailable": False}}
                            ],
                        },
                    ],
                }
            ],
        )
    )

    cat_provider = PlatformCatalogProvider(storage, stores)
    async with httpx.AsyncClient() as client:
        results = await cat_provider.search_all(client, "Pom Pom XXG 50")

    assert len(results) == 1
    offers = results[0].offers
    assert len(offers) == 3
    by_title = {o.title: (o.price, o.in_stock) for o in offers}
    assert by_title["Fralda Pom Pom Protek XXG 18 Unidades"] == (Decimal("27.90"), True)
    assert by_title["Fralda Pom Pom Protek XXG 50 Unidades"] == (Decimal("64.90"), True)
    assert by_title["Fralda Pom Pom Protek XXG 30 Unidades"] == (Decimal("42.90"), False)

    # Página esgotada sem preço no HTML deve retornar OUT_OF_STOCK (e não PARSE_ERROR)
    respx.get("https://www.amazon.com.br/dp/B09OOS0001").mock(
        return_value=httpx.Response(
            200,
            text="<html><body><h1>Fralda Pom Pom XXG 50</h1><div id='availability'>Atualmente indisponível.</div></body></html>",
        )
    )
    direct = DirectUrlProvider(storage, domain_selectors={})
    async with httpx.AsyncClient() as client:
        oos_res = await direct.fetch_url(client, "https://www.amazon.com.br/dp/B09OOS0001")
    assert oos_res.status == CheckStatus.OUT_OF_STOCK
    health = storage.get_domain_health("amazon.com.br")
    assert health is not None and health.consecutive_failures == 0


@pytest.mark.asyncio
@respx.mock
async def test_mercadolivre_api_marks_paused_listing_out_of_stock(tmp_path):
    storage = Storage(tmp_path / "ml_paused.db")
    settings = Settings(ml_access_token="fake-token")
    respx.get(ML_SEARCH_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "Fralda Pom Pom Protek XXG 50 Unidades",
                        "price": 59.90,
                        "permalink": "https://produto.mercadolivre.com.br/MLB-999",
                        "available_quantity": 5,
                        "status": "paused",
                    }
                ]
            },
        )
    )
    provider = MercadoLivreApiProvider(settings, storage)
    async with httpx.AsyncClient() as client:
        res = await provider.search(client, "Pom Pom XXG 50")
    assert len(res.offers) == 1
    assert res.offers[0].in_stock is False


