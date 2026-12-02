from __future__ import annotations

import re
from typing import Optional

import httpx

from price_watcher.config import Settings
from price_watcher.models import CheckStatus, Offer, ProviderFetchResult
from price_watcher.parser import parse_brl_price
from price_watcher.storage import Storage

ML_SEARCH_URL = "https://api.mercadolibre.com/sites/MLB/search"
ML_ITEM_URL = "https://api.mercadolibre.com/items/{item_id}"
ML_TOKEN_URL = "https://api.mercadolibre.com/oauth/token"
_ML_ITEM_ID_RE = re.compile(r"^MLB\d+$", re.IGNORECASE)
_NUMERIC_EAN_RE = re.compile(r"^\d{8,14}$")


class MercadoLivreApiProvider:
    """Busca oficial gratuita na API do Mercado Livre Brasil (OAuth2)."""

    def __init__(self, settings: Settings, storage: Storage) -> None:
        self.settings = settings
        self.storage = storage
        self._access_token: Optional[str] = settings.ml_access_token

    @property
    def enabled(self) -> bool:
        return bool(
            self._access_token
            or (
                self.settings.ml_client_id
                and self.settings.ml_client_secret
                and self.settings.ml_refresh_token
            )
        )

    async def _refresh_access_token(self, client: httpx.AsyncClient) -> bool:
        if not (
            self.settings.ml_client_id
            and self.settings.ml_client_secret
            and self.settings.ml_refresh_token
        ):
            return False
        try:
            resp = await client.post(
                ML_TOKEN_URL,
                data={
                    "grant_type": "refresh_token",
                    "client_id": self.settings.ml_client_id,
                    "client_secret": self.settings.ml_client_secret,
                    "refresh_token": self.settings.ml_refresh_token,
                },
                headers={"Accept": "application/json"},
            )
            if resp.status_code == 200:
                token = resp.json().get("access_token")
                if token:
                    self._access_token = str(token)
                    return True
        except httpx.HTTPError:
            return False
        return False

    async def _fetch_item_by_id(
        self, client: httpx.AsyncClient, item_id: str, headers: dict[str, str]
    ) -> Optional[Offer]:
        try:
            resp = await client.get(ML_ITEM_URL.format(item_id=item_id.upper()), headers=headers)
            if resp.status_code != 200:
                return None
            item = resp.json()
            price = parse_brl_price(item.get("price"))
            permalink = str(item.get("permalink") or "").strip()
            title = str(item.get("title") or "").strip()
            if price is None or not permalink or not title:
                return None
            avail_qty = item.get("available_quantity")
            status = str(item.get("status") or "active").lower()
            in_stock = status == "active" and (True if avail_qty is None else int(avail_qty) > 0)
            return Offer(
                title=title,
                price=price,
                store="Mercado Livre",
                url=permalink,
                in_stock=in_stock,
                provider="mercadolivre_api",
            )
        except (httpx.HTTPError, ValueError):
            return None

    async def search(
        self,
        client: httpx.AsyncClient,
        query: str,
        ean: Optional[str] = None,
    ) -> ProviderFetchResult:
        if not self.enabled:
            return ProviderFetchResult(
                status=CheckStatus.NO_RESULTS,
                provider="mercadolivre_api",
                domain="mercadolivre.com.br",
            )

        if not self._access_token:
            await self._refresh_access_token(client)

        clean_ean = (ean or "").strip()
        headers = {"Accept": "application/json"}
        if self._access_token:
            headers["Authorization"] = f"Bearer {self._access_token}"

        direct_offers: list[Offer] = []
        if clean_ean and _ML_ITEM_ID_RE.fullmatch(clean_ean):
            direct_offer = await self._fetch_item_by_id(client, clean_ean, headers)
            if direct_offer is not None:
                direct_offers.append(direct_offer)

        search_q = clean_ean if (clean_ean and _NUMERIC_EAN_RE.fullmatch(clean_ean)) else query

        try:
            resp = await client.get(
                ML_SEARCH_URL,
                params={"q": search_q, "condition": "new", "limit": "20"},
                headers=headers,
            )
            if resp.status_code == 401 and await self._refresh_access_token(client):
                headers["Authorization"] = f"Bearer {self._access_token}"
                resp = await client.get(
                    ML_SEARCH_URL,
                    params={"q": search_q, "condition": "new", "limit": "20"},
                    headers=headers,
                )
        except httpx.HTTPError as exc:
            if direct_offers:
                return ProviderFetchResult(
                    status=CheckStatus.OK,
                    offers=direct_offers,
                    provider="mercadolivre_api",
                    domain="mercadolivre.com.br",
                )
            return ProviderFetchResult(
                status=CheckStatus.ERROR,
                error_message=f"Erro na API do Mercado Livre: {exc}",
                provider="mercadolivre_api",
                domain="mercadolivre.com.br",
            )

        if resp.status_code in (401, 403, 429):
            if direct_offers:
                return ProviderFetchResult(
                    status=CheckStatus.OK,
                    offers=direct_offers,
                    provider="mercadolivre_api",
                    domain="mercadolivre.com.br",
                )
            msg = f"API Mercado Livre retornou HTTP {resp.status_code} (verifique token OAuth)"
            self.storage.record_domain_failure("api.mercadolibre.com", CheckStatus.BLOCKED, msg)
            return ProviderFetchResult(
                status=CheckStatus.BLOCKED,
                error_message=msg,
                provider="mercadolivre_api",
                domain="mercadolivre.com.br",
            )

        if resp.status_code >= 400:
            if direct_offers:
                return ProviderFetchResult(
                    status=CheckStatus.OK,
                    offers=direct_offers,
                    provider="mercadolivre_api",
                    domain="mercadolivre.com.br",
                )
            return ProviderFetchResult(
                status=CheckStatus.ERROR,
                error_message=f"API Mercado Livre HTTP {resp.status_code}",
                provider="mercadolivre_api",
                domain="mercadolivre.com.br",
            )

        try:
            data = resp.json()
        except ValueError:
            if direct_offers:
                return ProviderFetchResult(
                    status=CheckStatus.OK,
                    offers=direct_offers,
                    provider="mercadolivre_api",
                    domain="mercadolivre.com.br",
                )
            return ProviderFetchResult(
                status=CheckStatus.PARSE_ERROR,
                error_message="JSON inválido da API do Mercado Livre",
                provider="mercadolivre_api",
                domain="mercadolivre.com.br",
            )

        offers: list[Offer] = list(direct_offers)
        seen_urls = {o.url for o in offers}
        for item in data.get("results") or []:
            price = parse_brl_price(item.get("price"))
            permalink = str(item.get("permalink") or "").strip()
            title = str(item.get("title") or "").strip()
            if price is None or not permalink or not title or permalink in seen_urls:
                continue
            seen_urls.add(permalink)
            avail_qty = item.get("available_quantity")
            item_status = str(item.get("status") or "active").lower()
            in_stock = item_status == "active" and (True if avail_qty is None else int(avail_qty) > 0)
            offers.append(
                Offer(
                    title=title,
                    price=price,
                    store="Mercado Livre",
                    url=permalink,
                    in_stock=in_stock,
                    provider="mercadolivre_api",
                )
            )

        self.storage.record_domain_success("api.mercadolibre.com")
        return ProviderFetchResult(
            status=CheckStatus.OK if offers else CheckStatus.NO_RESULTS,
            offers=offers,
            provider="mercadolivre_api",
            domain="mercadolivre.com.br",
        )
