from __future__ import annotations

import re
from decimal import Decimal
from typing import Any, Optional
from urllib.parse import quote, urljoin

import httpx

from price_watcher.models import (
    CatalogPlatform,
    CatalogStoreConfig,
    CheckStatus,
    Offer,
    ProviderFetchResult,
    utcnow,
)
from price_watcher.parser import extract_domain, normalize_text, parse_brl_price
from price_watcher.providers.base import DomainLimiter, detect_block_reason
from price_watcher.storage import Storage

_NUMERIC_EAN_RE = re.compile(r"^\d{8,14}$")


class PlatformCatalogProvider:
    """Consulta APIs JSON públicas de lojas brasileiras (VTEX, Shopify, WooCommerce) a custo zero."""

    def __init__(
        self,
        storage: Storage,
        stores: list[CatalogStoreConfig],
        limiter: Optional[DomainLimiter] = None,
    ) -> None:
        self.storage = storage
        self.stores = [s for s in stores if s.enabled]
        self.limiter = limiter or DomainLimiter()

    def _in_backoff(self, domain: str, respect_backoff: bool) -> bool:
        if not respect_backoff:
            return False
        health = self.storage.get_domain_health(domain)
        return bool(health and health.backoff_until and health.backoff_until > utcnow())

    async def search_all(
        self,
        client: httpx.AsyncClient,
        query: str,
        ean: Optional[str] = None,
        respect_backoff: bool = True,
    ) -> list[ProviderFetchResult]:
        results: list[ProviderFetchResult] = []
        for store in self.stores:
            domain = extract_domain(store.base_url)
            if self._in_backoff(domain, respect_backoff):
                continue
            if store.platform == CatalogPlatform.VTEX:
                res = await self._search_vtex(client, store, query, ean)
            elif store.platform == CatalogPlatform.SHOPIFY:
                res = await self._search_shopify(client, store, query)
            elif store.platform == CatalogPlatform.WOOCOMMERCE:
                res = await self._search_woocommerce(client, store, query)
            else:
                continue
            results.append(res)
        return results

    async def _search_vtex(
        self,
        client: httpx.AsyncClient,
        store: CatalogStoreConfig,
        query: str,
        ean: Optional[str] = None,
    ) -> ProviderFetchResult:
        domain = extract_domain(store.base_url)
        endpoint = f"{store.base_url}/api/catalog_system/pub/products/search"
        numeric_ean = ean.strip() if (ean and _NUMERIC_EAN_RE.fullmatch(ean.strip())) else None
        params = {"fq": f"alternateIds_Ean:{numeric_ean}"} if numeric_ean else {"ft": query}

        async with self.limiter.for_domain(domain):
            try:
                resp = await client.get(endpoint, params=params, headers={"Accept": "application/json"})
            except httpx.HTTPError as exc:
                msg = f"Erro VTEX ({store.name}): {exc}"
                self.storage.record_domain_failure(domain, CheckStatus.ERROR, msg)
                return ProviderFetchResult(
                    status=CheckStatus.ERROR,
                    error_message=msg,
                    provider=f"vtex:{store.name}",
                    domain=domain,
                )

        # Se busca por EAN numérico não retornou nada, tenta por fulltext
        if numeric_ean and resp.status_code in (200, 206):
            try:
                data = resp.json()
            except ValueError:
                data = []
            if not data:
                async with self.limiter.for_domain(domain):
                    try:
                        resp = await client.get(
                            endpoint, params={"ft": query}, headers={"Accept": "application/json"}
                        )
                    except httpx.HTTPError as exc:
                        msg = f"Erro VTEX ({store.name}): {exc}"
                        self.storage.record_domain_failure(domain, CheckStatus.ERROR, msg)
                        return ProviderFetchResult(
                            status=CheckStatus.ERROR,
                            error_message=msg,
                            provider=f"vtex:{store.name}",
                            domain=domain,
                        )

        block_reason = detect_block_reason(resp.status_code, resp.text, str(resp.url))
        if block_reason:
            self.storage.record_domain_failure(domain, CheckStatus.BLOCKED, block_reason)
            return ProviderFetchResult(
                status=CheckStatus.BLOCKED,
                error_message=f"VTEX ({store.name}): {block_reason}",
                provider=f"vtex:{store.name}",
                domain=domain,
            )

        if resp.status_code not in (200, 206):
            msg = f"VTEX ({store.name}) HTTP {resp.status_code}"
            self.storage.record_domain_failure(domain, CheckStatus.ERROR, msg)
            return ProviderFetchResult(
                status=CheckStatus.ERROR,
                error_message=msg,
                provider=f"vtex:{store.name}",
                domain=domain,
            )

        try:
            products = resp.json()
        except ValueError:
            return ProviderFetchResult(
                status=CheckStatus.PARSE_ERROR,
                error_message=f"JSON inválido de VTEX ({store.name})",
                provider=f"vtex:{store.name}",
                domain=domain,
            )

        offers: list[Offer] = []
        if isinstance(products, list):
            for prod in products[:15]:
                offers.extend(_parse_vtex_product_offers(prod, store))

        self.storage.record_domain_success(domain)
        return ProviderFetchResult(
            status=CheckStatus.OK if offers else CheckStatus.NO_RESULTS,
            offers=offers,
            provider=f"vtex:{store.name}",
            domain=domain,
        )

    async def _search_shopify(
        self,
        client: httpx.AsyncClient,
        store: CatalogStoreConfig,
        query: str,
    ) -> ProviderFetchResult:
        domain = extract_domain(store.base_url)
        endpoint = f"{store.base_url}/search/suggest.json"
        params = {
            "q": query,
            "resources[type]": "product",
            "resources[limit]": "10",
        }
        async with self.limiter.for_domain(domain):
            try:
                resp = await client.get(endpoint, params=params, headers={"Accept": "application/json"})
            except httpx.HTTPError as exc:
                return ProviderFetchResult(
                    status=CheckStatus.ERROR,
                    error_message=f"Erro Shopify ({store.name}): {exc}",
                    provider=f"shopify:{store.name}",
                    domain=domain,
                )

        block_reason = detect_block_reason(resp.status_code, resp.text, str(resp.url))
        if block_reason:
            self.storage.record_domain_failure(domain, CheckStatus.BLOCKED, block_reason)
            return ProviderFetchResult(
                status=CheckStatus.BLOCKED,
                error_message=block_reason,
                provider=f"shopify:{store.name}",
                domain=domain,
            )

        if resp.status_code >= 400:
            return ProviderFetchResult(
                status=CheckStatus.ERROR,
                error_message=f"Shopify ({store.name}) HTTP {resp.status_code}",
                provider=f"shopify:{store.name}",
                domain=domain,
            )

        try:
            payload = resp.json()
        except ValueError:
            return ProviderFetchResult(
                status=CheckStatus.PARSE_ERROR,
                error_message=f"JSON inválido de Shopify ({store.name})",
                provider=f"shopify:{store.name}",
                domain=domain,
            )

        products = (
            payload.get("resources", {}).get("results", {}).get("products", [])
            if isinstance(payload, dict)
            else []
        )
        offers: list[Offer] = []
        for prod in products:
            price = parse_brl_price(prod.get("price"))
            if price is None:
                continue
            rel_url = str(prod.get("url") or "")
            full_url = urljoin(store.base_url + "/", rel_url.lstrip("/")) if rel_url else store.base_url
            offers.append(
                Offer(
                    title=str(prod.get("title") or store.name).strip(),
                    price=price,
                    store=store.name,
                    url=full_url,
                    in_stock=bool(prod.get("available", True)),
                    provider=f"shopify:{store.name}",
                )
            )

        self.storage.record_domain_success(domain)
        return ProviderFetchResult(
            status=CheckStatus.OK if offers else CheckStatus.NO_RESULTS,
            offers=offers,
            provider=f"shopify:{store.name}",
            domain=domain,
        )

    async def _search_woocommerce(
        self,
        client: httpx.AsyncClient,
        store: CatalogStoreConfig,
        query: str,
    ) -> ProviderFetchResult:
        domain = extract_domain(store.base_url)
        endpoint = f"{store.base_url}/wp-json/wc/store/v1/products"
        params = {"search": query, "per_page": "10"}
        async with self.limiter.for_domain(domain):
            try:
                resp = await client.get(endpoint, params=params, headers={"Accept": "application/json"})
            except httpx.HTTPError as exc:
                return ProviderFetchResult(
                    status=CheckStatus.ERROR,
                    error_message=f"Erro WooCommerce ({store.name}): {exc}",
                    provider=f"woocommerce:{store.name}",
                    domain=domain,
                )

        block_reason = detect_block_reason(resp.status_code, resp.text, str(resp.url))
        if block_reason:
            self.storage.record_domain_failure(domain, CheckStatus.BLOCKED, block_reason)
            return ProviderFetchResult(
                status=CheckStatus.BLOCKED,
                error_message=block_reason,
                provider=f"woocommerce:{store.name}",
                domain=domain,
            )

        if resp.status_code >= 400:
            return ProviderFetchResult(
                status=CheckStatus.ERROR,
                error_message=f"WooCommerce ({store.name}) HTTP {resp.status_code}",
                provider=f"woocommerce:{store.name}",
                domain=domain,
            )

        try:
            products = resp.json()
        except ValueError:
            return ProviderFetchResult(
                status=CheckStatus.PARSE_ERROR,
                error_message=f"JSON inválido de WooCommerce ({store.name})",
                provider=f"woocommerce:{store.name}",
                domain=domain,
            )

        offers: list[Offer] = []
        if isinstance(products, list):
            for prod in products:
                prices_obj = prod.get("prices") or {}
                minor_unit = int(prices_obj.get("currency_minor_unit", 2))
                raw_sale = prices_obj.get("sale_price") or prices_obj.get("price")
                if raw_sale in (None, ""):
                    continue
                try:
                    val = (Decimal(str(raw_sale)) / (Decimal(10) ** minor_unit)).quantize(
                        Decimal("0.01")
                    )
                except Exception:
                    continue
                if val <= 0:
                    continue
                offers.append(
                    Offer(
                        title=str(prod.get("name") or store.name).strip(),
                        price=val,
                        store=store.name,
                        url=str(prod.get("permalink") or store.base_url),
                        in_stock=bool(prod.get("is_in_stock", True))
                    and bool(prod.get("is_purchasable", True)),
                        provider=f"woocommerce:{store.name}",
                    )
                )

        self.storage.record_domain_success(domain)
        return ProviderFetchResult(
            status=CheckStatus.OK if offers else CheckStatus.NO_RESULTS,
            offers=offers,
            provider=f"woocommerce:{store.name}",
            domain=domain,
        )


def _parse_vtex_product_offers(prod: dict[str, Any], store: CatalogStoreConfig) -> list[Offer]:
    """Extrai uma oferta por SKU/variação de produto VTEX, preservando nome e estoque individuais."""
    base_title = str(prod.get("productName") or prod.get("productTitle") or "").strip()
    link = str(prod.get("link") or "").strip()
    if not link and prod.get("linkText"):
        link = f"{store.base_url}/{quote(str(prod['linkText']))}/p"
    if not base_title or not link:
        return []

    norm_base = normalize_text(base_title)
    offers: list[Offer] = []
    for item in prod.get("items") or []:
        if not isinstance(item, dict):
            continue
        item_full = str(item.get("nameComplete") or "").strip()
        item_short = str(item.get("name") or "").strip()
        if item_full and norm_base in normalize_text(item_full):
            sku_title = item_full
        elif item_short and normalize_text(item_short) not in norm_base:
            sku_title = f"{base_title} {item_short}".strip()
        elif item_full:
            sku_title = f"{base_title} {item_full}".strip()
        else:
            sku_title = base_title

        best_price: Optional[Decimal] = None
        in_stock = False
        for seller in item.get("sellers") or []:
            comm = seller.get("commertialOffer") or {}
            qty = int(comm.get("AvailableQuantity") or 0)
            raw_price = comm.get("Price")
            price = parse_brl_price(raw_price)
            if price is None:
                continue
            available = qty > 0 and bool(comm.get("IsAvailable", True))
            if available:
                if not in_stock or best_price is None or price < best_price:
                    best_price = price
                in_stock = True
            elif not in_stock and (best_price is None or price < best_price):
                best_price = price

        if best_price is None:
            continue

        offers.append(
            Offer(
                title=sku_title,
                price=best_price,
                store=store.name,
                url=link,
                in_stock=in_stock,
                provider=f"vtex:{store.name}",
            )
        )

    return offers


def _parse_vtex_product(prod: dict[str, Any], store: CatalogStoreConfig) -> Optional[Offer]:
    offers = _parse_vtex_product_offers(prod, store)
    if not offers:
        return None
    in_stock = [o for o in offers if o.in_stock]
    pool = in_stock or offers
    return min(pool, key=lambda o: o.price)
