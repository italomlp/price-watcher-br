from __future__ import annotations

from typing import Optional

import httpx

from price_watcher.models import CheckStatus, ProviderFetchResult, utcnow
from price_watcher.parser import extract_domain, extract_from_html, is_html_out_of_stock
from price_watcher.providers.base import DomainLimiter, detect_block_reason
from price_watcher.storage import Storage


class DirectUrlProvider:
    """Extrai preço e estoque diretamente de URLs usando JSON-LD, __NEXT_DATA__, OG e CSS."""

    def __init__(
        self,
        storage: Storage,
        domain_selectors: dict[str, list[str]],
        limiter: Optional[DomainLimiter] = None,
    ) -> None:
        self.storage = storage
        self.domain_selectors = {k.lower(): v for k, v in domain_selectors.items()}
        self.limiter = limiter or DomainLimiter()

    def _selectors_for_domain(self, domain: str) -> Optional[list[str]]:
        domain = domain.lower()
        if domain in self.domain_selectors:
            return self.domain_selectors[domain]
        for key, selectors in self.domain_selectors.items():
            if domain.endswith("." + key):
                return selectors
        return None

    async def fetch_url(
        self,
        client: httpx.AsyncClient,
        url: str,
        respect_backoff: bool = True,
    ) -> ProviderFetchResult:
        domain = extract_domain(url)
        if not domain:
            return ProviderFetchResult(
                status=CheckStatus.ERROR,
                error_message="URL inválida (sem domínio)",
                provider="direct_url",
            )

        if respect_backoff:
            health = self.storage.get_domain_health(domain)
            if health and health.backoff_until and health.backoff_until > utcnow():
                return ProviderFetchResult(
                    status=CheckStatus.BLOCKED,
                    error_message=(
                        f"Domínio {domain} em backoff até "
                        f"{health.backoff_until.strftime('%H:%M UTC')}"
                    ),
                    provider="direct_url",
                    domain=domain,
                )

        async with self.limiter.for_domain(domain):
            try:
                resp = await client.get(url)
            except httpx.HTTPError as exc:
                msg = f"Erro de rede em {domain}: {exc}"
                self.storage.record_domain_failure(domain, CheckStatus.ERROR, msg)
                return ProviderFetchResult(
                    status=CheckStatus.ERROR,
                    error_message=msg,
                    provider="direct_url",
                    domain=domain,
                )

        block_reason = detect_block_reason(resp.status_code, resp.text, str(resp.url))
        if block_reason:
            msg = f"{domain}: {block_reason}"
            self.storage.record_domain_failure(domain, CheckStatus.BLOCKED, msg)
            return ProviderFetchResult(
                status=CheckStatus.BLOCKED,
                error_message=msg,
                provider="direct_url",
                domain=domain,
            )

        if resp.status_code >= 400:
            msg = f"HTTP {resp.status_code} ao acessar {domain}"
            self.storage.record_domain_failure(domain, CheckStatus.ERROR, msg)
            return ProviderFetchResult(
                status=CheckStatus.ERROR,
                error_message=msg,
                provider="direct_url",
                domain=domain,
            )

        offer = extract_from_html(
            resp.text,
            url=str(resp.url),
            css_selectors=self._selectors_for_domain(domain),
            provider="direct_url",
        )
        if offer is None:
            if is_html_out_of_stock(resp.text):
                self.storage.record_domain_success(domain)
                return ProviderFetchResult(
                    status=CheckStatus.OUT_OF_STOCK,
                    provider="direct_url",
                    domain=domain,
                )
            msg = f"Preço não encontrado no HTML/JSON-LD de {domain}"
            self.storage.record_domain_failure(domain, CheckStatus.PARSE_ERROR, msg)
            return ProviderFetchResult(
                status=CheckStatus.PARSE_ERROR,
                error_message=msg,
                provider="direct_url",
                domain=domain,
            )

        self.storage.record_domain_success(domain)
        status = CheckStatus.OK if offer.in_stock else CheckStatus.OUT_OF_STOCK
        return ProviderFetchResult(
            status=status,
            offers=[offer],
            provider=offer.provider,
            domain=domain,
        )
