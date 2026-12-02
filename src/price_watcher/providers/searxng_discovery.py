from __future__ import annotations

import math
import re
from typing import Optional
from urllib.parse import urlparse

import httpx

from price_watcher.matcher import (
    build_variant_quoted_query,
    extract_url_slug_text,
    has_spec_conflict,
    keyword_matches_text,
    matches_product_query,
)
from price_watcher.models import CheckStatus, Offer, ProviderFetchResult
from price_watcher.parser import (
    extract_domain,
    extract_prices_from_snippet,
    is_out_of_stock_text,
    normalize_text,
)

# Domínios que não são lojas de produto (evita desperdiçar checagens em blogs/vídeos/suporte/comparadores)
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
    "google.com",
    "google.com.br",
    "bing.com",
    "yahoo.com",
    "uol.com.br",
    "globo.com",
    "terra.com.br",
    "r7.com",
    "estadao.com.br",
    "folha.uol.com.br",
    "contabilizei.com.br",
    "gov.br",
    "jusbrasil.com.br",
    "linkedin.com",
    "pinterest.com",
    "quora.com",
    "medium.com",
    "github.com",
    "stackoverflow.com",
    "mercadopago.com.br",
}

_IGNORED_SUBDOMAIN_PREFIXES = (
    "lista.",
    "listado.",
    "support.",
    "suporte.",
    "ajuda.",
    "help.",
    "docs.",
    "blog.",
    "noticias.",
    "news.",
    "forum.",
    "comunidade.",
    "community.",
    "status.",
    "developers.",
    "developer.",
    "accounts.",
    "login.",
    "auth.",
    "uolhost.",
    "central.",
    "atendimento.",
)

_NON_PRODUCT_PATH_HINTS = (
    "/busca",
    "/search",
    "/s?",
    "/s/",
    "/b/",
    "/b?",
    "/lista/",
    "/categoria/",
    "/categorias/",
    "/departamento/",
    "/blog/",
    "/artigo/",
    "/review",
    "/noticias/",
    "/ajuda/",
    "/suporte/",
    "/support/",
    "/help/",
    "/gp/help",
    "/gp/aw/s",
    "/gp/bestsellers",
    "/gp/browse",
    "/tag/",
    "/faq",
    "/politica",
    "/termos",
    "/contato",
    "/ofertas",
)

_GENERIC_NON_PRODUCT_TITLES = {
    "mercado livre",
    "mercado libre",
    "comprar - mercado livre",
    "amazon.com.br",
    "amazon",
    "magalu",
    "magazine luiza",
    "casas bahia",
    "carrefour",
}

_STOPWORDS_PT = {
    "de",
    "da",
    "do",
    "das",
    "dos",
    "para",
    "pra",
    "com",
    "sem",
    "por",
    "em",
    "na",
    "no",
    "nas",
    "nos",
    "um",
    "uma",
    "uns",
    "umas",
    "que",
    "ou",
    "ao",
    "aos",
    "preco",
    "comprar",
    "oferta",
    "promocao",
    "loja",
    "novo",
    "nova",
}

_NUMERIC_EAN_RE = re.compile(r"^\d{8,14}$")
_TOKEN_RE = re.compile(r"[a-z0-9]+")


def is_numeric_ean(ean: Optional[str]) -> bool:
    return bool(ean and _NUMERIC_EAN_RE.fullmatch(ean.strip()))


def _extract_query_tokens(query: str) -> list[str]:
    norm = normalize_text(query)
    raw_tokens = _TOKEN_RE.findall(norm)
    tokens: list[str] = []
    seen: set[str] = set()
    for tok in raw_tokens:
        if tok in _STOPWORDS_PT:
            continue
        if len(tok) < 2:
            continue
        if tok not in seen:
            seen.add(tok)
            tokens.append(tok)
    return tokens


def _is_model_token(token: str) -> bool:
    return len(token) >= 3 and any(ch.isdigit() for ch in token) and any(ch.isalpha() for ch in token)


def _relevance_score(
    query: str,
    ean: Optional[str],
    title: Optional[str],
    content: str,
    url: str,
    exclude_keywords: Optional[list[str]] = None,
    include_keywords: Optional[list[str]] = None,
) -> int:
    """Retorna score > 0 se o resultado corresponde à busca e parece disponível; 0 caso contrário."""
    norm_title = normalize_text(title or "")
    if norm_title in _GENERIC_NON_PRODUCT_TITLES:
        return 0

    # Descarta resultados cujo título ou snippet já indica produto esgotado/indisponível/pausado
    if is_out_of_stock_text(f"{title or ''} {content}"):
        return 0

    for kw in exclude_keywords or []:
        if keyword_matches_text(kw, norm_title):
            return 0

    slug_text = extract_url_slug_text(url)
    title_slug_text = normalize_text(f"{title or ''} {slug_text}")
    full_text = normalize_text(f"{title or ''} {content} {slug_text}")

    for kw in include_keywords or []:
        if not keyword_matches_text(kw, title_slug_text):
            return 0

    # EAN numérico exato encontrado no título/snippet/URL garante alta relevância,
    # mas ainda respeita conflitos explícitos (ex.: kit indesejado ou variante divergente)
    if is_numeric_ean(ean) and ean and ean.strip() in normalize_text(f"{title or ''} {content} {url}"):
        if query and has_spec_conflict(query, title or "", url=url):
            return 0
        return 30

    # Validação semântica de variantes (quantidades com/sem "unidades", tamanhos, medidas e kits)
    if query and not matches_product_query(query, title, url=url, content=content):
        return 0

    tokens = _extract_query_tokens(query)
    if not tokens:
        return 1

    model_tokens = [t for t in tokens if _is_model_token(t)]
    title_slug_tokens = set(_TOKEN_RE.findall(title_slug_text))
    full_tokens = set(_TOKEN_RE.findall(full_text))

    title_url_matches = [t for t in tokens if t in title_slug_tokens or (len(t) >= 4 and t in title_slug_text)]
    full_matches = [t for t in tokens if t in full_tokens or (len(t) >= 4 and t in full_text)]

    # Exige ao menos 1 termo significativo no título ou slug da URL (evita páginas genéricas/aleatórias)
    if not title_url_matches:
        return 0

    model_matched = any(mt in full_tokens or mt in full_text for mt in model_tokens)
    min_needed = 1 if len(tokens) == 1 else max(2, math.ceil(len(tokens) * 0.5))

    if not model_matched and len(full_matches) < min_needed:
        return 0

    score = 0
    for tok in title_url_matches:
        score += 10 if _is_model_token(tok) else 4
    for tok in full_matches:
        if tok not in title_url_matches:
            score += 5 if _is_model_token(tok) else 2
    return score


def is_likely_product_url(url: str) -> bool:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return False
    domain = extract_domain(url)
    if not domain:
        return False
    if any(domain.startswith(prefix) for prefix in _IGNORED_SUBDOMAIN_PREFIXES):
        return False
    if any(domain == d or domain.endswith("." + d) for d in _IGNORED_DOMAINS):
        return False
    path_lower = (parsed.path or "").lower()
    query_lower = (parsed.query or "").lower()
    path_and_query = path_lower + ("?" + query_lower if query_lower else "")
    if path_and_query in ("", "/"):
        return False
    if any(hint in path_and_query for hint in _NON_PRODUCT_PATH_HINTS):
        return False
    # Mercado Livre: rejeita páginas genéricas/listagens sem identificador de produto/anúncio
    if domain.endswith("mercadolivre.com.br") or domain.endswith("mercadolibre.com"):
        if not any(marker in path_lower for marker in ("/p/", "mlb-", "mlbu", "/up/")):
            return False
    return True


def _build_search_terms(query: str, ean: Optional[str] = None) -> list[str]:
    clean_query = (query or "").strip()
    clean_ean = (ean or "").strip() if ean else ""
    terms: list[str] = []
    quoted_variant = build_variant_quoted_query(clean_query) if clean_query else None

    if is_numeric_ean(clean_ean):
        terms.append(f'"{clean_ean}" comprar')
        if quoted_variant:
            terms.append(f"{quoted_variant} comprar preço")
        elif clean_query:
            terms.append(f"{clean_query} comprar preço")
    else:
        if quoted_variant:
            terms.append(f"{quoted_variant} comprar preço")
        if clean_query:
            terms.append(f"{clean_query} comprar preço")
            terms.append(f'{clean_query} "R$"')
        if clean_ean and clean_ean.lower() not in clean_query.lower():
            terms.append(f'{clean_query} "{clean_ean}"'.strip())

    # Remove duplicatas preservando ordem
    deduped: list[str] = []
    for t in terms:
        if t and t not in deduped:
            deduped.append(t)
    return deduped


class SearXNGDiscoveryProvider:
    """Descoberta 100% gratuita de URLs e preços de snippets usando SearXNG self-hosted."""

    def __init__(
        self,
        searxng_url: str,
        priority_domains: Optional[list[str]] = None,
        max_urls: int = 15,
        max_per_domain: int = 3,
    ) -> None:
        self.searxng_url = searxng_url.rstrip("/")
        self.priority_domains = [d.lower() for d in (priority_domains or [])]
        self.max_urls = max_urls
        self.max_per_domain = max_per_domain

    def _is_priority_domain(self, domain: str) -> bool:
        return any(domain == d or domain.endswith("." + d) for d in self.priority_domains)

    async def discover(
        self,
        client: httpx.AsyncClient,
        query: str,
        ean: Optional[str] = None,
        exclude_keywords: Optional[list[str]] = None,
        include_keywords: Optional[list[str]] = None,
        allowed_stores: Optional[list[str]] = None,
        blocked_stores: Optional[list[str]] = None,
    ) -> ProviderFetchResult:
        search_terms = _build_search_terms(query, ean=ean)
        allowed_norm = [normalize_text(s) for s in (allowed_stores or []) if s and s.strip()]
        blocked_norm = [normalize_text(s) for s in (blocked_stores or []) if s and s.strip()]

        # Mapeia url -> (total_score, title, snippet_offer)
        candidates: dict[str, tuple[int, Optional[str], Optional[Offer]]] = {}
        last_error: Optional[ProviderFetchResult] = None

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
                last_error = ProviderFetchResult(
                    status=CheckStatus.ERROR,
                    error_message=f"Erro ao consultar SearXNG ({self.searxng_url}): {exc}",
                    provider="searxng",
                )
                break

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
                last_error = ProviderFetchResult(
                    status=CheckStatus.ERROR,
                    error_message=f"SearXNG retornou HTTP {resp.status_code}",
                    provider="searxng",
                )
                continue

            try:
                payload = resp.json()
            except ValueError as exc:
                last_error = ProviderFetchResult(
                    status=CheckStatus.PARSE_ERROR,
                    error_message=f"Resposta inválida do SearXNG: {exc}",
                    provider="searxng",
                )
                continue

            results = payload.get("results") or []
            for item in results:
                url = str(item.get("url") or "").strip()
                title = str(item.get("title") or "").strip() or None
                content = str(item.get("content") or "").strip()
                if not url or not is_likely_product_url(url):
                    continue

                domain = extract_domain(url)
                norm_domain = normalize_text(domain)
                norm_url = normalize_text(url)
                if allowed_norm and not any(s in norm_domain or s in norm_url for s in allowed_norm):
                    continue
                if blocked_norm and any(s in norm_domain or s in norm_url for s in blocked_norm):
                    continue

                rel_score = _relevance_score(
                    query=query,
                    ean=ean,
                    title=title,
                    content=content,
                    url=url,
                    exclude_keywords=exclude_keywords,
                    include_keywords=include_keywords,
                )
                if rel_score <= 0:
                    continue

                priority_bonus = 6 if self._is_priority_domain(domain) else 0

                snippet_prices = extract_prices_from_snippet(f"{title or ''} {content}")
                snippet_offer: Optional[Offer] = None
                snippet_bonus = 0
                if snippet_prices:
                    snippet_bonus = 3
                    snippet_offer = Offer(
                        title=title or domain,
                        price=min(snippet_prices),
                        store=domain,
                        url=url,
                        in_stock=True,
                        provider="searxng:snippet",
                        is_snippet_hint=True,
                    )

                total_score = rel_score + priority_bonus + snippet_bonus
                existing = candidates.get(url)
                if existing is None or total_score > existing[0]:
                    chosen_offer = snippet_offer or (existing[2] if existing else None)
                    chosen_title = title or (existing[1] if existing else None)
                    candidates[url] = (total_score, chosen_title, chosen_offer)
                elif snippet_offer is not None and existing[2] is None:
                    candidates[url] = (existing[0] + 3, existing[1], snippet_offer)

            # Só interrompe cedo se já tiver max_urls candidatos de domínios prioritários
            priority_count = sum(
                1 for u in candidates if self._is_priority_domain(extract_domain(u))
            )
            if priority_count >= self.max_urls:
                break

        if not candidates and last_error is not None:
            return last_error

        ranked = sorted(candidates.items(), key=lambda kv: kv[1][0], reverse=True)
        discovered: list[tuple[str, Optional[str]]] = []
        snippet_offers: list[Offer] = []
        domain_counts: dict[str, int] = {}

        for url, (_, title, offer) in ranked:
            domain = extract_domain(url)
            if self.max_per_domain > 0 and domain_counts.get(domain, 0) >= self.max_per_domain:
                continue
            domain_counts[domain] = domain_counts.get(domain, 0) + 1
            discovered.append((url, title))
            if offer is not None:
                snippet_offers.append(offer)
            if len(discovered) >= self.max_urls:
                break

        status = CheckStatus.OK if (discovered or snippet_offers) else CheckStatus.NO_RESULTS
        return ProviderFetchResult(
            status=status,
            offers=snippet_offers,
            discovered_urls=discovered,
            provider="searxng",
        )
