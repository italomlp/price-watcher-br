from __future__ import annotations

from typing import Optional
from urllib.parse import urlparse

import httpx

from price_watcher.models import CheckStatus, Offer, ProviderFetchResult
from price_watcher.parser import extract_domain, extract_prices_from_snippet

# Domínios que não são lojas de produto (evita desperdiçar checagens em blogs/vídeos/comparadores)
_IGNORED_DOMAINS = {
    "youtube.com",
    "youtu.be",
    "instagram.com",
    "facebook.com",
    "tiktok.com",
    "reddit.com",
    "wikipedia.org",
    "x.com",
    "twitter.com",
    "reclameaqui.com.br",
    "tecmundo.com.br",
    "tudocelular.com",
    "canaltech.com.br",
    "olhardigital.com.br",
    "zoom.com.br",
    "buscape.com.br",
    "pelando.com.br",
    "promobit.com.br",
    "gatry.com",
}

_NON_PRODUCT_PATH_HINTS = (
    "/busca",
    "/search",
    "/s?",
    "/lista/",
    "/categoria/",
    "/blog/",
    "/artigo/",
    "/review",
    "/noticias/",
)


def is_likely_product_url(url: str) -> bool:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return False
    domain = extract_domain(url)
    if not domain:
        return False
    if any(domain == d or domain.endswith("." + d) for d in _IGNORED_DOMAINS):
        return False
    path_and_query = (parsed.path or "").lower() + ("?" + parsed.query.lower() if parsed.query else "")
    if path_and_query in ("", "/"):
        return False
    if any(hint in path_and_query for hint in _NON_PRODUCT_PATH_HINTS):
        return False
    return True


class SearXNGDiscoveryProvider:
    """Descoberta 100% gratuita de URLs e preços de snippets usando SearXNG self-hosted."""

    def __init__(
        self,
        searxng_url: str,
        priority_domains: Optional[list[str]] = None,
        max_urls: int = 8,
    ) -> None:
        self.searxng_url = searxng_url.rstrip("/")
        self.priority_domains = [d.lower() for d in (priority_domains or [])]
        self.max_urls = max_urls

    async def discover(
        self,
        client: httpx.AsyncClient,
        query: str,
        ean: Optional[str] = None,
    ) -> ProviderFetchResult:
        search_terms = [f"{query} comprar preço"]
        if ean:
            search_terms.insert(0, f"{ean} comprar")

        discovered: list[tuple[str, Optional[str]]] = []
        seen_urls: set[str] = set()
        snippet_offers: list[Offer] = []

        for term in search_terms:
            try:
                resp = await client.get(
                    f"{self.searxng_url}/search",
                    params={
                        "q": term,
                        "format": "json",
                        "language": "pt-BR",
                        "categories": "general",
                    },
                    headers={"Accept": "application/json"},
                )
            except httpx.HTTPError as exc:
                return ProviderFetchResult(
                    status=CheckStatus.ERROR,
                    error_message=f"Erro ao consultar SearXNG ({self.searxng_url}): {exc}",
                    provider="searxng",
                )

            if resp.status_code == 403:
                return ProviderFetchResult(
                    status=CheckStatus.ERROR,
                    error_message=(
                        "SearXNG retornou HTTP 403. Verifique se 'json' está habilitado "
                        "em search.formats no searxng/settings.yml."
                    ),
                    provider="searxng",
                )
            if resp.status_code >= 400:
                return ProviderFetchResult(
                    status=CheckStatus.ERROR,
                    error_message=f"SearXNG retornou HTTP {resp.status_code}",
                    provider="searxng",
                )

            try:
                payload = resp.json()
            except ValueError as exc:
                return ProviderFetchResult(
                    status=CheckStatus.PARSE_ERROR,
                    error_message=f"Resposta inválida do SearXNG: {exc}",
                    provider="searxng",
                )

            results = payload.get("results") or []
            # Prioriza resultados dos domínios prioritários configurados
            results_sorted = sorted(
                results,
                key=lambda r: (
                    0
                    if any(
                        extract_domain(r.get("url", "")).endswith(d)
                        for d in self.priority_domains
                    )
                    else 1
                ),
            )

            for item in results_sorted:
                url = str(item.get("url") or "").strip()
                title = str(item.get("title") or "").strip() or None
                content = str(item.get("content") or "").strip()
                if not url or url in seen_urls or not is_likely_product_url(url):
                    continue
                seen_urls.add(url)
                discovered.append((url, title))

                # Pista de preço no snippet (útil inclusive quando a loja bloqueia acesso direto)
                snippet_prices = extract_prices_from_snippet(f"{title or ''} {content}")
                if snippet_prices:
                    domain = extract_domain(url)
                    snippet_offers.append(
                        Offer(
                            title=title or domain,
                            price=min(snippet_prices),
                            store=domain,
                            url=url,
                            in_stock=True,
                            provider="searxng:snippet",
                            is_snippet_hint=True,
                        )
                    )

                if len(discovered) >= self.max_urls:
                    break
            if len(discovered) >= self.max_urls:
                break

        status = CheckStatus.OK if (discovered or snippet_offers) else CheckStatus.NO_RESULTS
        return ProviderFetchResult(
            status=status,
            offers=snippet_offers,
            discovered_urls=discovered,
            provider="searxng",
        )
