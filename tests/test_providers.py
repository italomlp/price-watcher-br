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
