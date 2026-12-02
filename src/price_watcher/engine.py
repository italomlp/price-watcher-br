from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Optional

import httpx

from price_watcher.config import Settings, YamlAppConfig
from price_watcher.evaluator import AlertEvaluator
from price_watcher.matcher import has_spec_conflict, keyword_matches_text, normalize_text
from price_watcher.models import CheckStatus, DiscoveredUrl, Offer, WatchItem, WatchMode, utcnow
from price_watcher.notifier import Notifier
from price_watcher.parser import is_out_of_stock_text, matches_watch_identity
from price_watcher.providers.base import DomainLimiter, build_http_client
from price_watcher.providers.direct_url import DirectUrlProvider
from price_watcher.providers.mercadolivre_api import MercadoLivreApiProvider
from price_watcher.providers.platform_catalogs import PlatformCatalogProvider
from price_watcher.providers.searxng_discovery import SearXNGDiscoveryProvider
from price_watcher.storage import Storage

logger = logging.getLogger(__name__)


@dataclass
class WatchCheckSummary:
    watch_id: int
    status: CheckStatus
    best_offer: Optional[Offer] = None
    offers_count: int = 0
    discovered_count: int = 0
    alert_sent: bool = False
    errors: list[str] = field(default_factory=list)


class PriceWatchEngine:
    """Orquestra busca gratuita (SearXNG + Catálogos JSON + ML API) e monitoramento direto de URLs."""

    def __init__(
        self,
        settings: Settings,
        yaml_config: YamlAppConfig,
        storage: Storage,
        notifier: Optional[Notifier] = None,
    ) -> None:
        self.settings = settings
        self.yaml_config = yaml_config
        self.storage = storage
        self.notifier = notifier or Notifier(settings)
        self.evaluator = AlertEvaluator(storage)
        self.limiter = DomainLimiter()

        self.direct_url = DirectUrlProvider(
            storage=storage,
            domain_selectors=yaml_config.domain_selectors,
            limiter=self.limiter,
        )
        self.searxng = SearXNGDiscoveryProvider(
            searxng_url=settings.searxng_url,
            priority_domains=yaml_config.priority_domains,
            max_urls=settings.pw_max_discovered_urls_per_watch,
        )
        self.catalogs = PlatformCatalogProvider(
            storage=storage,
            stores=yaml_config.catalog_stores,
            limiter=self.limiter,
        )
        self.ml_api = MercadoLivreApiProvider(settings=settings, storage=storage)

    def needs_discovery(self, watch: WatchItem) -> bool:
        if watch.mode != WatchMode.SEARCH or not self.settings.searxng_enabled:
            return False
        if watch.last_discovered_at is None:
            return True
        next_run = watch.last_discovered_at + timedelta(minutes=watch.discovery_interval_minutes)
        return utcnow() >= next_run

    async def check_watch(
        self,
        watch: WatchItem,
        client: Optional[httpx.AsyncClient] = None,
        force_discovery: bool = False,
        respect_backoff: bool = True,
    ) -> WatchCheckSummary:
        owns_client = client is None
        if client is None:
            client = build_http_client(self.settings.pw_http_timeout_seconds)

        try:
            if watch.mode == WatchMode.URL:
                return await self._check_url_watch(watch, client, respect_backoff=respect_backoff)
            return await self._check_search_watch(
                watch,
                client,
                force_discovery=force_discovery,
                respect_backoff=respect_backoff,
            )
        finally:
            if owns_client:
                await client.aclose()

    async def _check_url_watch(
        self,
        watch: WatchItem,
        client: httpx.AsyncClient,
        respect_backoff: bool = True,
    ) -> WatchCheckSummary:
        res = await self.direct_url.fetch_url(
            client, watch.query_or_url, respect_backoff=respect_backoff
        )
        errors = [res.error_message] if res.error_message else []
        offers = res.offers

        if offers:
            offer = offers[0]
            self.storage.record_snapshot(
                watch_id=watch.id,
                provider=offer.provider,
                status=res.status,
                price=offer.price,
                store=offer.store,
                title=offer.title,
                url=offer.url,
                in_stock=offer.in_stock,
            )
        else:
            self.storage.record_snapshot(
                watch_id=watch.id,
                provider=res.provider,
                status=res.status,
                url=watch.query_or_url,
                in_stock=False,
                error_message=res.error_message,
            )

        decision = self.evaluator.evaluate(watch, offers)
        best = decision.best_offer or (offers[0] if offers else None)
        self.storage.update_watch_check_state(
            watch_id=watch.id,
            status=res.status,
            price=best.price if best else None,
            store=best.store if best else None,
            url=best.url if best else None,
            error=res.error_message,
        )

        alert_sent = False
        if decision.should_alert and decision.best_offer and decision.message:
            await self.notifier.send(
                client,
                message=decision.message,
                title=f"Alerta: {watch.name}",
                click_url=decision.best_offer.url,
            )
            self.storage.record_alert(
                watch_id=watch.id,
                alert_type="price_target",
                message=decision.message,
                price=decision.best_offer.price,
                store=decision.best_offer.store,
                url=decision.best_offer.url,
            )
            alert_sent = True

        return WatchCheckSummary(
            watch_id=watch.id,
            status=res.status,
            best_offer=decision.best_offer,
            offers_count=len(offers),
            alert_sent=alert_sent,
            errors=errors,
        )

    def _has_tracked_url_conflict(self, watch: WatchItem, item: DiscoveredUrl) -> bool:
        """Verifica se uma URL salva já conflita explicitamente com os critérios do watch."""
        norm_domain = normalize_text(item.domain)
        norm_url = normalize_text(item.url)
        if watch.allowed_stores:
            allowed_norm = [normalize_text(s) for s in watch.allowed_stores]
            if not any(s in norm_domain or s in norm_url for s in allowed_norm):
                return True
        if watch.blocked_stores:
            blocked_norm = [normalize_text(s) for s in watch.blocked_stores]
            if any(s in norm_domain or s in norm_url for s in blocked_norm):
                return True

        title = item.title or ""
        if title:
            if is_out_of_stock_text(title):
                return True
            norm_title = normalize_text(title)
            for kw in watch.exclude_keywords:
                if keyword_matches_text(kw, norm_title):
                    return True

        if has_spec_conflict(watch.query_or_url, title, url=item.url):
            return True
        return False

    async def _check_search_watch(
        self,
        watch: WatchItem,
        client: httpx.AsyncClient,
        force_discovery: bool = False,
        respect_backoff: bool = True,
    ) -> WatchCheckSummary:
        all_offers: list[Offer] = []
        errors: list[str] = []
        discovered_count = 0
        ran_discovery = False
        had_blocked = False
        had_out_of_stock = False
        invalid_or_oos_urls: set[str] = set()

        # 1. API Oficial do Mercado Livre (gratuita se configurada)
        if self.ml_api.enabled:
            ml_res = await self.ml_api.search(client, watch.query_or_url, ean=watch.ean)
            all_offers.extend(ml_res.offers)
            if ml_res.error_message:
                errors.append(ml_res.error_message)
            if ml_res.status == CheckStatus.BLOCKED:
                had_blocked = True

        # 2. Catálogos JSON públicos (VTEX / Shopify / WooCommerce)
        catalog_results = await self.catalogs.search_all(
            client, watch.query_or_url, ean=watch.ean, respect_backoff=respect_backoff
        )
        for cat_res in catalog_results:
            all_offers.extend(cat_res.offers)
            if cat_res.error_message:
                errors.append(cat_res.error_message)
            if cat_res.status == CheckStatus.BLOCKED:
                had_blocked = True

        # 3. Descoberta via SearXNG local (em ritmo espaçado ou forçado)
        if self.settings.searxng_enabled and (force_discovery or self.needs_discovery(watch)):
            ran_discovery = True
            sx_res = await self.searxng.discover(
                client,
                watch.query_or_url,
                ean=watch.ean,
                exclude_keywords=watch.exclude_keywords,
                include_keywords=watch.include_keywords,
                allowed_stores=watch.allowed_stores,
                blocked_stores=watch.blocked_stores,
            )
            if sx_res.error_message:
                errors.append(sx_res.error_message)
            all_offers.extend(sx_res.offers)
            if watch.auto_track_discovered_urls:
                if force_discovery and sx_res.discovered_urls:
                    self.storage.prune_unpinned_discovered_urls(
                        watch.id, {u for u, _ in sx_res.discovered_urls}
                    )
                for url, title in sx_res.discovered_urls:
                    self.storage.upsert_discovered_url(watch.id, url, title=title)
                    discovered_count += 1

        # 4. Verifica diretamente as URLs descobertas ativas (a cada 10 min, custo zero)
        tracked_urls = self.storage.list_discovered_urls(watch.id, only_enabled=True)
        for item in tracked_urls[: self.settings.pw_max_discovered_urls_per_watch]:
            if not item.pinned and self._has_tracked_url_conflict(watch, item):
                self.storage.toggle_discovered_url(item.id, enabled=False)
                invalid_or_oos_urls.add(item.url)
                continue

            url_res = await self.direct_url.fetch_url(
                client, item.url, respect_backoff=respect_backoff
            )
            if url_res.offers:
                offer = url_res.offers[0]
                if not matches_watch_identity(offer, watch):
                    invalid_or_oos_urls.add(item.url)
                    invalid_or_oos_urls.add(offer.url)
                    self.storage.update_discovered_url_result(
                        item.id, CheckStatus.NO_RESULTS, title=offer.title, clear_price=True
                    )
                    if not item.pinned:
                        self.storage.toggle_discovered_url(item.id, enabled=False)
                elif not offer.in_stock or url_res.status == CheckStatus.OUT_OF_STOCK:
                    had_out_of_stock = True
                    invalid_or_oos_urls.add(item.url)
                    invalid_or_oos_urls.add(offer.url)
                    all_offers.append(offer)
                    self.storage.update_discovered_url_result(
                        item.id, CheckStatus.OUT_OF_STOCK, title=offer.title, clear_price=True
                    )
                    if not item.pinned:
                        self.storage.toggle_discovered_url(item.id, enabled=False)
                else:
                    all_offers.append(offer)
                    self.storage.update_discovered_url_result(
                        item.id, url_res.status, price=offer.price, title=offer.title
                    )
            else:
                if url_res.status == CheckStatus.OUT_OF_STOCK:
                    had_out_of_stock = True
                    invalid_or_oos_urls.add(item.url)
                    self.storage.update_discovered_url_result(
                        item.id, CheckStatus.OUT_OF_STOCK, clear_price=True
                    )
                    if not item.pinned:
                        self.storage.toggle_discovered_url(item.id, enabled=False)
                else:
                    self.storage.update_discovered_url_result(item.id, url_res.status)
                    if url_res.status == CheckStatus.BLOCKED:
                        had_blocked = True
                    if url_res.error_message:
                        errors.append(url_res.error_message)

        # Remove snippets antigos de URLs já confirmadas como incompatíveis ou sem estoque
        if invalid_or_oos_urls:
            all_offers = [
                o
                for o in all_offers
                if not (o.is_snippet_hint and o.url in invalid_or_oos_urls)
            ]

        if any(not o.in_stock and matches_watch_identity(o, watch) for o in all_offers):
            had_out_of_stock = True

        # 5. Fallback: se todas as URLs diretas falharam/foram bloqueadas numa checagem manual,
        # consulta snippets do SearXNG para obter pistas de preço e novas lojas sem bloqueio
        has_valid_in_stock = any(
            o.in_stock and matches_watch_identity(o, watch) for o in all_offers
        )
        if (
            not has_valid_in_stock
            and had_blocked
            and not ran_discovery
            and not respect_backoff
            and self.settings.searxng_enabled
        ):
            ran_discovery = True
            sx_fallback = await self.searxng.discover(
                client,
                watch.query_or_url,
                ean=watch.ean,
                exclude_keywords=watch.exclude_keywords,
                include_keywords=watch.include_keywords,
                allowed_stores=watch.allowed_stores,
                blocked_stores=watch.blocked_stores,
            )
            if sx_fallback.error_message:
                errors.append(sx_fallback.error_message)
            for offer in sx_fallback.offers:
                if offer.url not in invalid_or_oos_urls:
                    all_offers.append(offer)
            if watch.auto_track_discovered_urls:
                for url, title in sx_fallback.discovered_urls:
                    if url not in invalid_or_oos_urls:
                        self.storage.upsert_discovered_url(watch.id, url, title=title)
                        discovered_count += 1

        # Remove mensagens de erro duplicadas preservando ordem
        dedup_errors: list[str] = []
        for err in errors:
            if err and err not in dedup_errors:
                dedup_errors.append(err)
        errors = dedup_errors

        decision = self.evaluator.evaluate(watch, all_offers)
        best = decision.best_offer

        if best is not None:
            overall_status = CheckStatus.OK
            self.storage.record_snapshot(
                watch_id=watch.id,
                provider=best.provider,
                status=CheckStatus.OK,
                price=best.price,
                store=best.store,
                title=best.title,
                url=best.url,
                in_stock=best.in_stock,
            )
        elif had_out_of_stock:
            overall_status = CheckStatus.OUT_OF_STOCK
            self.storage.record_snapshot(
                watch_id=watch.id,
                provider="search",
                status=CheckStatus.OUT_OF_STOCK,
                in_stock=False,
                error_message="; ".join(errors[:3]) if errors else "Produto sem estoque nas lojas verificadas",
            )
        elif had_blocked and not all_offers:
            overall_status = CheckStatus.BLOCKED
            self.storage.record_snapshot(
                watch_id=watch.id,
                provider="search",
                status=CheckStatus.BLOCKED,
                in_stock=False,
                error_message="; ".join(errors[:3]) if errors else "Fontes bloqueadas",
            )
        else:
            overall_status = CheckStatus.NO_RESULTS
            self.storage.record_snapshot(
                watch_id=watch.id,
                provider="search",
                status=CheckStatus.NO_RESULTS,
                in_stock=False,
                error_message="; ".join(errors[:3]) if errors else None,
            )

        self.storage.update_watch_check_state(
            watch_id=watch.id,
            status=overall_status,
            price=best.price if best else None,
            store=best.store if best else None,
            url=best.url if best else None,
            error="; ".join(errors[:2]) if (errors and best is None) else None,
            discovered=ran_discovery,
        )

        alert_sent = False
        if decision.should_alert and decision.best_offer and decision.message:
            await self.notifier.send(
                client,
                message=decision.message,
                title=f"Alerta: {watch.name}",
                click_url=decision.best_offer.url,
            )
            self.storage.record_alert(
                watch_id=watch.id,
                alert_type="price_target",
                message=decision.message,
                price=decision.best_offer.price,
                store=decision.best_offer.store,
                url=decision.best_offer.url,
            )
            alert_sent = True

        return WatchCheckSummary(
            watch_id=watch.id,
            status=overall_status,
            best_offer=best,
            offers_count=len(all_offers),
            discovered_count=discovered_count,
            alert_sent=alert_sent,
            errors=errors,
        )

    async def check_all_enabled(
        self,
        force_discovery: bool = False,
        respect_backoff: bool = True,
    ) -> list[WatchCheckSummary]:
        watches = self.storage.list_watches(only_enabled=True)
        summaries: list[WatchCheckSummary] = []
        async with build_http_client(self.settings.pw_http_timeout_seconds) as client:
            for w in watches:
                try:
                    summary = await self.check_watch(
                        w,
                        client=client,
                        force_discovery=force_discovery,
                        respect_backoff=respect_backoff,
                    )
                    summaries.append(summary)
                except Exception as exc:
                    logger.exception("Erro inesperado ao checar watch %s: %s", w.id, exc)
        return summaries
