from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation
from typing import Any, Optional
from urllib.parse import urlparse

from bs4 import BeautifulSoup, Tag

from price_watcher.matcher import (
    keyword_matches_text,
    matches_product_query,
    normalize_text,
)
from price_watcher.models import Offer, WatchItem, WatchMode

# Captura valores no formato brasileiro ou internacional após R$ ou isolados
_BRL_SNIPPET_RE = re.compile(
    r"R\$\s*([0-9]{1,3}(?:\.[0-9]{3})+,[0-9]{2}|[0-9]+,[0-9]{2}|[0-9]{1,3}(?:\.[0-9]{3})+|[0-9]+)",
    re.IGNORECASE,
)
_NUMERIC_TOKEN_RE = re.compile(
    r"([0-9]{1,3}(?:\.[0-9]{3})+,[0-9]{2}|[0-9]{1,3}(?:,[0-9]{3})+\.[0-9]{2}|[0-9]{1,3}(?:\.[0-9]{3})+(?![0-9])|[0-9]+[.,][0-9]{1,2}|[0-9]+)"
)

_OUT_OF_STOCK_TERMS = (
    "outofstock",
    "out of stock",
    "discontinued",
    "soldout",
    "sold out",
    "unavailable",
    "paused",
    "pausado",
    "esgotado",
    "indisponivel",
    "nao disponivel",
    "produto indisponivel",
    "produto esgotado",
    "sem estoque",
    "fora de estoque",
    "avise-me quando chegar",
    "avise me quando chegar",
)

# Frases inequívocas de indisponibilidade do produto (usadas no corpo HTML principal e snippets)
_OUT_OF_STOCK_PHRASES = (
    "anuncio pausado",
    "publicacao pausada",
    "este anuncio esta pausado",
    "produto esgotado",
    "produto indisponivel",
    "item indisponivel",
    "item esgotado",
    "atualmente indisponivel",
    "temporariamente indisponivel",
    "temporariamente esgotado",
    "nao sabemos quando ou se este item estara disponivel",
    "estoque esgotado",
    "sem estoque",
    "fora de estoque",
    "esgotado no momento",
    "indisponivel no momento",
    "avise-me quando chegar",
    "avise me quando chegar",
    "ops! este produto acabou",
    "este produto acabou",
    "out of stock",
    "sold out",
    "outofstock",
    "soldout",
)

_NON_STOCK_UNAVAILABLE_RE = re.compile(
    r"\b(?:frete|retirada|entrega|parcelamento|cupom|envio|cep)\s+(?:esta\s+)?(?:temporariamente\s+)?indisponivel\b"
)

_OOS_BUYBOX_SELECTORS = (
    "#availability",
    "#outOfStock",
    ".ui-pdp-stock-information",
    ".ui-pdp-buybox__quantity__available",
    "[class*='out-of-stock']",
    "[class*='outOfStock']",
    "[class*='product-unavailable']",
    "[class*='unavailable-product']",
    "[class*='esgotado']",
    "[data-testid*='out-of-stock']",
    "[data-testid*='unavailable']",
    "[data-testid*='availability']",
)

_RELATED_CONTAINER_HINTS = (
    "carousel",
    "related",
    "similar",
    "recommend",
    "vitrine",
    "shelf",
    "cross-sell",
    "crosssell",
    "also-bought",
    "suggestions",
    "sugestoes",
    "relacionados",
    "similares",
)


def extract_domain(url: str) -> str:
    parsed = urlparse(url)
    host = (parsed.netloc or "").lower()
    if host.startswith("www."):
        host = host[4:]
    return host


def parse_brl_price(raw: Any) -> Optional[Decimal]:
    """Converte strings/números de preço brasileiro ou JSON em Decimal(2 casas)."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, Decimal):
        return raw.quantize(Decimal("0.01")) if raw > 0 else None
    if isinstance(raw, (int, float)):
        try:
            val = Decimal(str(raw))
            return val.quantize(Decimal("0.01")) if val > 0 else None
        except InvalidOperation:
            return None

    text = str(raw).replace("\xa0", " ").strip()
    if not text:
        return None

    # Se vier com R$, prioriza o número logo após o símbolo
    m_brl = _BRL_SNIPPET_RE.search(text)
    token = m_brl.group(1) if m_brl else None
    if not token:
        m_num = _NUMERIC_TOKEN_RE.search(text)
        if not m_num:
            return None
        token = m_num.group(1)

    normalized = _normalize_number_token(token)
    if normalized is None:
        return None
    try:
        val = Decimal(normalized)
        if val <= 0:
            return None
        return val.quantize(Decimal("0.01"))
    except InvalidOperation:
        return None


def _normalize_number_token(token: str) -> Optional[str]:
    token = token.strip()
    if "," in token and "." in token:
        # Decide pelo último separador: 1.299,90 (BR) vs 1,299.90 (US)
        if token.rfind(",") > token.rfind("."):
            return token.replace(".", "").replace(",", ".")
        return token.replace(",", "")
    if "," in token:
        parts = token.split(",")
        if len(parts[-1]) in (1, 2):
            return token.replace(",", ".")
        return token.replace(",", "")
    if "." in token:
        parts = token.split(".")
        # 1.299 ou 12.345 -> separador de milhar BR (3 dígitos após ponto)
        if len(parts[-1]) == 3 and all(len(p) == 3 for p in parts[1:]):
            return token.replace(".", "")
        return token
    return token


def extract_prices_from_snippet(text: str) -> list[Decimal]:
    """Extrai preços explícitos precedidos por 'R$' em textos/snippets de busca."""
    cleaned = (text or "").replace("\xa0", " ")
    prices: list[Decimal] = []
    for match in _BRL_SNIPPET_RE.finditer(cleaned):
        val = parse_brl_price(match.group(1))
        if val is not None:
            prices.append(val)
    return prices


def _is_out_of_stock_value(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, bool):
        return not value
    norm = normalize_text(str(value))
    norm = _NON_STOCK_UNAVAILABLE_RE.sub(" ", norm)
    return any(term in norm for term in _OUT_OF_STOCK_TERMS)


def is_out_of_stock_text(text: Optional[str]) -> bool:
    """Detecta indicação clara de produto sem estoque/esgotado em texto ou snippet."""
    norm = normalize_text(text or "")
    if not norm:
        return False
    norm = _NON_STOCK_UNAVAILABLE_RE.sub(" ", norm)
    if any(phrase in norm for phrase in _OUT_OF_STOCK_PHRASES):
        return True
    if re.search(r"(?<!nao\s)\besgotado\b", norm):
        return True
    return False


def _is_in_related_container(tag: Tag) -> bool:
    cur: Optional[Tag] = tag
    while cur is not None and isinstance(cur, Tag):
        if cur.name in ("footer", "aside", "nav"):
            return True
        classes = " ".join(cur.get("class") or []).lower()
        el_id = str(cur.get("id") or "").lower()
        combined = f"{classes} {el_id}"
        if any(hint in combined for hint in _RELATED_CONTAINER_HINTS):
            return True
        cur = cur.parent if isinstance(cur.parent, Tag) else None
    return False


def _extract_json_ld_availability_flags(soup: BeautifulSoup) -> list[bool]:
    """Extrai flags de disponibilidade (True=em estoque, False=esgotado) de nós Product/Offer em JSON-LD."""
    flags: list[bool] = []

    def walk_offers(offers_field: Any) -> None:
        if offers_field is None:
            return
        items = offers_field if isinstance(offers_field, list) else [offers_field]
        for offer in items:
            if not isinstance(offer, dict):
                continue
            if "offers" in offer and isinstance(offer["offers"], (list, dict)):
                walk_offers(offer["offers"])
            if "availability" in offer and offer["availability"] not in (None, ""):
                flags.append(not _is_out_of_stock_value(offer["availability"]))

    scripts = soup.find_all("script", attrs={"type": re.compile(r"ld\+json", re.I)})
    for script in scripts:
        content = (script.string or script.get_text() or "").strip()
        if not content:
            continue
        try:
            parsed = json.loads(content)
        except json.JSONDecodeError:
            continue
        for node in _iter_json_ld_nodes(parsed):
            node_type = node.get("@type")
            types = node_type if isinstance(node_type, list) else [node_type]
            types_lower = {str(t).lower() for t in types if t}
            if "product" in types_lower:
                walk_offers(node.get("offers"))
            elif "offer" in types_lower or "aggregateoffer" in types_lower:
                walk_offers(node)
    return flags


def _is_soup_out_of_stock(soup: BeautifulSoup) -> bool:
    """Detecta produto esgotado/indisponível combinando metadados, buybox e texto visível principal."""
    # 1. Metadados estruturados (JSON-LD e meta tags)
    ld_flags = _extract_json_ld_availability_flags(soup)
    if ld_flags and not any(ld_flags):
        return True

    avail_tag = soup.find("meta", property="product:availability") or soup.find(
        attrs={"itemprop": "availability"}
    )
    if avail_tag:
        avail_raw = (
            avail_tag.get("content")
            or avail_tag.get("href")
            or avail_tag.get_text(" ", strip=True)
        )
        if _is_out_of_stock_value(avail_raw):
            return True

    # 2. Elementos específicos de disponibilidade/buybox
    for selector in _OOS_BUYBOX_SELECTORS:
        try:
            elements = soup.select(selector)
        except Exception:
            elements = []
        for el in elements:
            if _is_in_related_container(el):
                continue
            el_text = el.get_text(" ", strip=True)
            if not el_text or len(el_text) > 400:
                continue
            if _is_out_of_stock_value(el_text):
                return True

    # 3. Texto visível principal (ignorando scripts, estilos, rodapé e carrosséis de relacionados)
    body = soup.body or soup
    visible_chunks: list[str] = []
    for node in body.find_all(string=True):
        parent = node.parent
        if not isinstance(parent, Tag):
            continue
        if parent.name in ("script", "style", "noscript", "template", "svg", "title"):
            continue
        text = str(node).strip()
        if not text:
            continue
        if _is_in_related_container(parent):
            continue
        visible_chunks.append(text)

    if visible_chunks:
        visible_norm = normalize_text(" ".join(visible_chunks))
        visible_norm = _NON_STOCK_UNAVAILABLE_RE.sub(" ", visible_norm)
        if any(phrase in visible_norm for phrase in _OUT_OF_STOCK_PHRASES):
            return True

    return False


def is_html_out_of_stock(html: str) -> bool:
    """Verifica se uma página HTML de produto indica item esgotado/indisponível/pausado."""
    if not html:
        return False
    soup = BeautifulSoup(html, "lxml")
    return _is_soup_out_of_stock(soup)


def _iter_json_ld_nodes(data: Any):
    if isinstance(data, dict):
        yield data
        if "@graph" in data and isinstance(data["@graph"], list):
            for item in data["@graph"]:
                yield from _iter_json_ld_nodes(item)
    elif isinstance(data, list):
        for item in data:
            yield from _iter_json_ld_nodes(item)


def _extract_from_json_ld(soup: BeautifulSoup) -> Optional[tuple[Optional[str], Decimal, bool]]:
    scripts = soup.find_all("script", attrs={"type": re.compile(r"ld\+json", re.I)})
    for script in scripts:
        content = script.string or script.get_text() or ""
        content = content.strip()
        if not content:
            continue
        try:
            parsed = json.loads(content)
        except json.JSONDecodeError:
            continue

        for node in _iter_json_ld_nodes(parsed):
            node_type = node.get("@type")
            types = node_type if isinstance(node_type, list) else [node_type]
            types_lower = {str(t).lower() for t in types if t}

            if "product" in types_lower or "offer" in types_lower or "aggregateoffer" in types_lower:
                title = node.get("name")
                offers_field = node.get("offers") if "product" in types_lower else node
                result = _extract_offer_field(offers_field)
                if result is not None:
                    price, in_stock = result
                    return (str(title).strip() if title else None, price, in_stock)
    return None


def _extract_offer_field(offers_field: Any) -> Optional[tuple[Decimal, bool]]:
    if offers_field is None:
        return None
    offer_list = offers_field if isinstance(offers_field, list) else [offers_field]
    candidates: list[tuple[Decimal, bool]] = []

    for offer in offer_list:
        if not isinstance(offer, dict):
            continue
        # Alguns sites aninham "offers" dentro de AggregateOffer
        if "offers" in offer and isinstance(offer["offers"], (list, dict)):
            nested = _extract_offer_field(offer["offers"])
            if nested is not None:
                candidates.append(nested)

        raw_price = (
            offer.get("lowPrice")
            if offer.get("lowPrice") not in (None, "")
            else offer.get("price")
        )
        if raw_price in (None, "") and isinstance(offer.get("priceSpecification"), dict):
            raw_price = offer["priceSpecification"].get("price")

        price = parse_brl_price(raw_price)
        if price is None:
            continue
        availability = offer.get("availability")
        in_stock = not _is_out_of_stock_value(availability)
        candidates.append((price, in_stock))

    if not candidates:
        return None
    # Prefere ofertas em estoque; dentro delas, o menor preço
    in_stock_candidates = [c for c in candidates if c[1]]
    pool = in_stock_candidates or candidates
    return min(pool, key=lambda c: c[0])


def _extract_from_next_data(soup: BeautifulSoup) -> Optional[tuple[Optional[str], Decimal, bool]]:
    """Extrai preço e título de __NEXT_DATA__ (usado por KaBuM!, Magalu e lojas Next.js)."""
    script = soup.find("script", id="__NEXT_DATA__")
    if not script:
        return None
    raw = (script.string or script.get_text() or "").strip()
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None

    found_title: Optional[str] = None
    prices_pix: list[Decimal] = []
    prices_regular: list[Decimal] = []
    in_stock = True

    def walk(obj: Any) -> None:
        nonlocal found_title, in_stock
        if isinstance(obj, dict):
            if not found_title:
                for key in ("name", "title", "friendlyName", "productName"):
                    val = obj.get(key)
                    if isinstance(val, str) and len(val.strip()) >= 4:
                        found_title = val.strip()
                        break

            # Chaves comuns de preço à vista/Pix em lojas Next.js BR (KaBuM!, etc.)
            for pix_key in ("priceWithDiscount", "pixPrice", "spotPrice", "cashPrice", "pricePix"):
                if pix_key in obj:
                    p = parse_brl_price(obj.get(pix_key))
                    if p is not None:
                        prices_pix.append(p)

            for reg_key in ("price", "sellingPrice", "bestPrice", "salePrice", "offerPrice"):
                if reg_key in obj and not isinstance(obj.get(reg_key), (dict, list)):
                    p = parse_brl_price(obj.get(reg_key))
                    if p is not None:
                        prices_regular.append(p)

            for stock_key in ("available", "inStock", "isAvailable"):
                if stock_key in obj and isinstance(obj[stock_key], bool):
                    if not obj[stock_key]:
                        in_stock = False

            for oos_key in ("outOfStock", "isOutOfStock"):
                if oos_key in obj and isinstance(obj[oos_key], bool):
                    if obj[oos_key]:
                        in_stock = False

            for status_key in ("availability", "stockStatus"):
                if status_key in obj and isinstance(obj[status_key], str):
                    if _is_out_of_stock_value(obj[status_key]):
                        in_stock = False

            for v in obj.values():
                walk(v)
        elif isinstance(obj, list):
            for item in obj[:50]:
                walk(item)

    walk(data)
    chosen_pool = prices_pix or prices_regular
    if not chosen_pool:
        return None
    return (found_title, min(chosen_pool), in_stock)


def _extract_from_meta_tags(soup: BeautifulSoup) -> Optional[tuple[Optional[str], Decimal, bool]]:
    title_meta = (
        soup.find("meta", property="og:title")
        or soup.find("meta", attrs={"name": "twitter:title"})
    )
    title = title_meta.get("content").strip() if title_meta and title_meta.get("content") else None

    meta_queries = [
        {"property": "product:price:amount"},
        {"property": "og:price:amount"},
        {"attrs": {"itemprop": "price"}},
        {"attrs": {"name": "twitter:data1"}},
    ]
    for query in meta_queries:
        tag = soup.find("meta", **query) if "property" in query else soup.find(**query)
        if not tag:
            continue
        raw_val = tag.get("content") or tag.get_text(" ", strip=True)
        price = parse_brl_price(raw_val)
        if price is not None:
            avail_tag = soup.find("meta", property="product:availability") or soup.find(
                attrs={"itemprop": "availability"}
            )
            avail_raw = (
                (avail_tag.get("content") or avail_tag.get("href") or avail_tag.get_text(" ", strip=True))
                if avail_tag
                else None
            )
            in_stock = not _is_out_of_stock_value(avail_raw)
            return (title, price, in_stock)
    return None


def _page_title(soup: BeautifulSoup) -> Optional[str]:
    og = soup.find("meta", property="og:title")
    if og and og.get("content"):
        return str(og["content"]).strip()
    h1 = soup.find("h1")
    if h1 and h1.get_text(strip=True):
        return h1.get_text(" ", strip=True)
    if soup.title and soup.title.string:
        return soup.title.string.strip()
    return None


def extract_from_html(
    html: str,
    url: str,
    css_selectors: Optional[list[str]] = None,
    provider: str = "direct_url",
) -> Optional[Offer]:
    """Extrai uma oferta estruturada de uma página HTML de produto."""
    soup = BeautifulSoup(html, "lxml")
    domain = extract_domain(url)
    fallback_title = _page_title(soup) or domain
    page_oos = _is_soup_out_of_stock(soup)

    # 1. Seletores CSS específicos do domínio (ex.: capturar preço no Pix)
    if css_selectors:
        for selector in css_selectors:
            try:
                el = soup.select_one(selector)
            except Exception:
                el = None
            if el:
                price = parse_brl_price(el.get("content") or el.get_text(" ", strip=True))
                if price is not None:
                    return Offer(
                        title=fallback_title,
                        price=price,
                        store=domain,
                        url=url,
                        in_stock=not page_oos,
                        provider=f"{provider}:css",
                    )

    # 2. JSON-LD (schema.org/Product)
    jsonld = _extract_from_json_ld(soup)
    if jsonld is not None:
        title, price, in_stock = jsonld
        return Offer(
            title=title or fallback_title,
            price=price,
            store=domain,
            url=url,
            in_stock=in_stock and not page_oos,
            provider=f"{provider}:jsonld",
        )

    # 3. __NEXT_DATA__ (KaBuM!, Magalu e lojas Next.js)
    next_data = _extract_from_next_data(soup)
    if next_data is not None:
        title, price, in_stock = next_data
        return Offer(
            title=title or fallback_title,
            price=price,
            store=domain,
            url=url,
            in_stock=in_stock and not page_oos,
            provider=f"{provider}:next_data",
        )

    # 4. Meta tags OpenGraph / microdata
    meta = _extract_from_meta_tags(soup)
    if meta is not None:
        title, price, in_stock = meta
        return Offer(
            title=title or fallback_title,
            price=price,
            store=domain,
            url=url,
            in_stock=in_stock and not page_oos,
            provider=f"{provider}:meta",
        )

    # 5. Scripts embutidos de plataformas BR (VTEX skuJson / vtex.events.addData)
    embedded = _extract_from_embedded_store_scripts(soup)
    if embedded is not None:
        title, price, in_stock = embedded
        return Offer(
            title=title or fallback_title,
            price=price,
            store=domain,
            url=url,
            in_stock=in_stock and not page_oos,
            provider=f"{provider}:embedded",
        )

    return None


def _extract_from_embedded_store_scripts(
    soup: BeautifulSoup,
) -> Optional[tuple[Optional[str], Decimal, bool]]:
    """Fallback para scripts de dados públicos comuns em lojas BR (VTEX skuJson, etc.)."""
    for script in soup.find_all("script"):
        text = script.string or ""
        if not text or ("skuJson" not in text and "productPriceTo" not in text):
            continue
        m_sku = re.search(r"skuJson(?:_\d+)?\s*=\s*(\{.*?\});", text, re.DOTALL)
        if m_sku:
            try:
                data = json.loads(m_sku.group(1))
            except json.JSONDecodeError:
                data = None
            if isinstance(data, dict):
                title = str(data.get("name") or "").strip() or None
                prices: list[Decimal] = []
                any_available = False
                for sku in data.get("skus") or []:
                    if not isinstance(sku, dict):
                        continue
                    avail = bool(sku.get("available", True))
                    raw_best = sku.get("bestPrice") or sku.get("bestPriceFormated")
                    if isinstance(raw_best, int) and raw_best > 0:
                        val = (Decimal(raw_best) / Decimal(100)).quantize(Decimal("0.01"))
                    else:
                        val = parse_brl_price(raw_best)
                    if val is not None:
                        if avail:
                            any_available = True
                        prices.append(val)
                if prices:
                    return (title, min(prices), any_available)

        m_price = re.search(r'"productPriceTo"\s*:\s*"?([0-9.,]+)"?', text)
        if m_price:
            val = parse_brl_price(m_price.group(1))
            if val is not None:
                return (None, val, True)
    return None


def matches_watch_identity(offer: Offer, watch: WatchItem) -> bool:
    """
    Valida se a oferta corresponde ao produto e filtros do watch (sem checar min_price):
    - palavras obrigatórias/bloqueadas (com fronteira de palavra em termos numéricos/curtos)
    - lojas permitidas/bloqueadas
    - matching semântico de variantes e rejeição automática de kits em WatchMode.SEARCH
    """
    norm_title = normalize_text(offer.title)
    norm_store = normalize_text(offer.store)
    norm_url = normalize_text(offer.url)

    for kw in watch.include_keywords:
        if not keyword_matches_text(kw, norm_title):
            return False

    for kw in watch.exclude_keywords:
        if keyword_matches_text(kw, norm_title):
            return False

    if watch.allowed_stores:
        allowed_norm = [normalize_text(s) for s in watch.allowed_stores]
        if not any(s in norm_store or s in norm_url for s in allowed_norm):
            return False

    if watch.blocked_stores:
        blocked_norm = [normalize_text(s) for s in watch.blocked_stores]
        if any(s in norm_store or s in norm_url for s in blocked_norm):
            return False

    if watch.mode == WatchMode.SEARCH:
        if not matches_product_query(watch.query_or_url, offer.title, url=offer.url):
            return False

    return True


def matches_filters(offer: Offer, watch: WatchItem) -> bool:
    """Valida preço mínimo, identidade/variantes do produto, palavras e filtros de loja."""
    if watch.min_price is not None and offer.price < watch.min_price:
        return False

    return matches_watch_identity(offer, watch)
