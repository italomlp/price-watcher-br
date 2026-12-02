from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import unquote, urlparse

# Stopwords gerais em PT-BR e termos genéricos de busca de preço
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

# Palavras de unidade de contagem que não precisam aparecer literalmente no título
# quando o número de unidades já foi validado (ex.: "50 unidades" casa com "c/ 50" ou "50un")
_UNIT_COUNT_WORDS = {
    "unidade",
    "unidades",
    "unid",
    "unids",
    "und",
    "unds",
    "un",
    "ud",
    "uds",
    "pct",
    "pcts",
    "pacote",
    "pacotes",
    "pack",
    "packs",
    "cx",
    "cxs",
    "caixa",
    "caixas",
    "tira",
    "tiras",
    "peca",
    "pecas",
    "pc",
    "pcs",
    "par",
    "pares",
    "rolo",
    "rolos",
    "folha",
    "folhas",
    "capsula",
    "capsulas",
    "comprimido",
    "comprimidos",
    "sache",
    "saches",
    "ampola",
    "ampolas",
    "dose",
    "doses",
    "tablete",
    "tabletes",
}

_KIT_WORDS = {
    "kit",
    "kits",
    "combo",
    "combos",
    "atacado",
    "fardo",
    "fardos",
    "multipack",
}

# Contexto que habilita reconhecimento seguro de tamanhos de 1 letra (P, M, G)
_SIZING_CONTEXT_WORDS = {
    "fralda",
    "fraldas",
    "pom",
    "pampers",
    "huggies",
    "babysec",
    "mamypoko",
    "cremer",
    "personal",
    "enxuta",
    "calca",
    "camiseta",
    "camisa",
    "bermuda",
    "jaqueta",
    "blusa",
    "vestido",
    "moletom",
    "luva",
    "luvas",
    "cueca",
    "calcinha",
    "absorvente",
    "tam",
    "tamanho",
}

_MULTI_LETTER_SIZES = ("xxxg", "xxg", "xgg", "sxg", "egg", "xg", "gg", "eg", "rn", "pp")
_ALL_SIZES = _MULTI_LETTER_SIZES + ("p", "m", "g")

_URL_PATH_NOISE = {
    "p",
    "dp",
    "gp",
    "up",
    "produto",
    "produtos",
    "product",
    "products",
    "item",
    "oferta",
    "ofertas",
    "html",
    "htm",
    "php",
    "asp",
    "aspx",
    "br",
    "pt",
    "ref",
    "sku",
}

# Sanitização prévia de ruído numérico (preços, parcelamentos, descontos, faixas de peso/idade)
_PRICE_RE = re.compile(
    r"r\$\s*(?:[0-9]{1,3}(?:\.[0-9]{3})+(?:,[0-9]{1,2})?|[0-9]+(?:[.,][0-9]{1,2})?)",
    re.IGNORECASE,
)
_INSTALLMENT_RE = re.compile(
    r"\bem\s+ate\s+\d{1,2}\s*x\b"
    r"|\b\d{1,2}\s*x\s*(?:de\s*)?(?:sem\s+juros|com\s+juros|no\s+cartao|cartao)\b"
    r"|\b\d{1,2}\s*x\s+de\b",
    re.IGNORECASE,
)
_PERCENT_RE = re.compile(r"\b\d{1,3}(?:[.,]\d+)?\s*%")
_WEIGHT_OR_AGE_RANGE_RE = re.compile(
    r"\b\d+(?:[.,]\d+)?\s*(?:a|-|ate)\s*\d+(?:[.,]\d+)?\s*(?:kg|g|gr|meses|anos)\b"
    r"|\b(?:acima|mais|a\s+partir|ate)\s+de\s+\d+(?:[.,]\d+)?\s*(?:kg|g|gr|meses|anos)\b"
    r"|\b\d+\s*\+\s*(?:kg|meses|anos)\b",
    re.IGNORECASE,
)
_X_EM_1_RE = re.compile(r"\b\d{1,2}\s+em\s+1\b", re.IGNORECASE)

# Kits / multipacks
_KIT_WORD_RE = re.compile(r"\b(?:kit|kits|combo|combos|atacado|fardo|fardos|multipack)\b")
_LEVE_PAGUE_RE = re.compile(r"\b(?:leve|leva)\s+(\d{1,2})\s+(?:pague|paga)\s+(\d{1,2})\b")
_KIT_PREFIX_QTY_RE = re.compile(r"\b(?:kit|kits|combo|combos|pack)\s*(?:com|c\s*/|de)?\s*(\d{1,2})\b")
_MULTI_PACK_NOUN_RE = re.compile(
    r"(?<![a-z0-9])(\d{1,2})\s*"
    r"(?:pacotes?|pcts?|caixas?|cxs?|fardos?|potes?|frascos?|garrafas?|latas?|refis)\b"
)
_MULTIPLIER_PACK_RE = re.compile(
    r"(?<![a-z0-9])(\d{1,2})\s*x\s*(\d{2,4})"
    r"(?:\s*(?:unidades?|unids?|unds?|un\.?|uds?|fraldas?|tiras?|lencos?|capsulas?|comprimidos?|saches?|rolos?|folhas?|pecas?|pcs?))?"
    r"(?![a-z0-9]|\s*(?:cm|mm|m|px|pol|polegadas|hz|w|v|kg|g|gr|ml|l|lt|gb|tb)\b)"
)
_MULTIPLIER_MEASURE_RE = re.compile(
    r"(?<![a-z0-9])(\d{1,2})\s*x\s*(\d+(?:[.,]\d+)?)\s*(?:ml|l|lt|litros?|g|gr|kg)\b"
)

# Contagem explícita de unidades
_COUNT_SUFFIX_RE = re.compile(
    r"(?<![a-z0-9])(\d{1,4})\s*"
    r"(?:unidades?|unids?|unds?|un\.?|uds?|fraldas?|tiras?|lencos?|capsulas?|"
    r"comprimidos?|saches?|rolos?|folhas?|pecas?|pcs?|pares?|ampolas?|doses?|tabletes?)\b"
)
_COUNT_PREFIX_RE = re.compile(
    r"\b(?:c\s*/|com|pct\.?|pacote(?:\s+com)?|caixa(?:\s+com)?|cx\.?|pack(?:\s+com)?)\s*(\d{1,4})\b"
    r"(?!\s*(?:ml|l|lt|litros?|g|gr|kg|mg|gb|tb|mb|hz|w|v|cm|mm|m|pol|polegadas|"
    r"x\b|pacotes?|pcts?|caixas?|cxs?|fardos?|potes?|frascos?|garrafas?|latas?|"
    r"controles?|jogos?|anos?|meses?|dias?|horas?)\b)"
)

# Tamanhos
_MULTI_SIZE_RE = re.compile(r"\b(xxxg|xxg|xgg|sxg|egg|xg|gg|eg|rn|pp)\b")
_EXPLICIT_SIZE_RE = re.compile(
    r"\b(?:tam\.?|tamanho)\s*[:\-/]?\s*(xxxg|xxg|xgg|sxg|egg|xg|gg|eg|rn|pp|p|m|g)\b"
)
_SINGLE_SIZE_RE = re.compile(r"(?<![0-9a-z])\b(p|m|g)\b(?![a-z])")

# Medidas físicas / técnicas
_STORAGE_RE = re.compile(r"(?<![a-z0-9])(\d+(?:[.,]\d+)?)\s*(gb|tb)\b")
_VOLUME_RE = re.compile(r"(?<![a-z0-9])(\d+(?:[.,]\d+)?)\s*(ml|litros?|lts?|l)\b")
_WEIGHT_RE = re.compile(r"(?<![a-z0-9])(\d+(?:[.,]\d+)?)\s*(kg|mg|grs?|g)\b")
_VOLTAGE_RE = re.compile(r"\b(110v|127v|220v|bivolt)\b")
_FREQ_RE = re.compile(r"(?<![a-z0-9])(\d{2,4})\s*hz\b")

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_BARE_INT_RE = re.compile(r"(?<![a-z0-9])(\d{1,4})(?![a-z0-9])")
_MLB_OR_ASIN_RE = re.compile(r"^(?:mlbu?\d+|b0[a-z0-9]{8}|[a-f0-9]{10,}|\d{5,})$")


def normalize_text(text: str) -> str:
    """Remove acentos, converte para minúsculas e normaliza espaços."""
    decomposed = unicodedata.normalize("NFKD", text or "")
    without_accents = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", without_accents).strip().lower()


def _parse_num(raw: str) -> Optional[float]:
    try:
        return float(raw.replace(",", "."))
    except ValueError:
        return None


def _sanitize_for_specs(text: str) -> str:
    """Remove preços, parcelamentos, descontos e faixas de peso/idade que geram falsos positivos."""
    norm = normalize_text(text)
    if not norm:
        return ""
    norm = _PRICE_RE.sub(" ", norm)
    norm = _INSTALLMENT_RE.sub(" ", norm)
    norm = _PERCENT_RE.sub(" ", norm)
    norm = _WEIGHT_OR_AGE_RANGE_RE.sub(" ", norm)
    return re.sub(r"\s+", " ", norm).strip()


def extract_url_slug_text(url: str) -> str:
    """Extrai apenas palavras legíveis do caminho da URL, descartando query string e IDs numéricos."""
    if not url:
        return ""
    parsed = urlparse(url)
    raw_path = unquote(parsed.path or "")
    if not raw_path or raw_path == "/":
        return ""
    clean_tokens: list[str] = []
    for segment in raw_path.split("/"):
        norm_seg = normalize_text(segment)
        if not norm_seg or norm_seg.isdigit() or _MLB_OR_ASIN_RE.fullmatch(norm_seg):
            continue
        pieces = re.split(r"[_\-.+\s]+", norm_seg)
        for piece in pieces:
            if not piece or piece in _URL_PATH_NOISE:
                continue
            if _MLB_OR_ASIN_RE.fullmatch(piece):
                continue
            clean_tokens.append(piece)
    return " ".join(clean_tokens)


def _stem_pt(token: str) -> str:
    """Normalização simples de plural PT-BR para tokens alfabéticos (ex.: fraldas -> fralda)."""
    if len(token) >= 5 and token.isalpha():
        if token.endswith("es") and token[-3] in ("r", "z", "n"):
            return token[:-2]
        if token.endswith("s") and not token.endswith("ss"):
            return token[:-1]
    return token


def _is_model_token(token: str) -> bool:
    """Identifica códigos alfanuméricos de modelo (ex.: kaf16a, nv2, rtx4070)."""
    if len(token) < 3:
        return False
    if not (any(ch.isdigit() for ch in token) and any(ch.isalpha() for ch in token)):
        return False
    # Exclui medidas técnicas e contagens coladas (ex.: 50un, 128gb, 500ml, 16l, 144hz, 220v)
    if re.fullmatch(
        r"\d+(?:un|und|unid|gb|tb|mb|ml|l|lt|g|gr|kg|mg|hz|w|v|cm|mm|m|x\d+)",
        token,
    ):
        return False
    return True


def _has_sizing_context(text: str) -> bool:
    norm = normalize_text(text)
    tokens = set(_TOKEN_RE.findall(norm))
    if tokens & _SIZING_CONTEXT_WORDS:
        return True
    if _MULTI_SIZE_RE.search(norm):
        return True
    return False


@dataclass
class ProductSpec:
    counts: set[int] = field(default_factory=set)
    bare_numbers: set[int] = field(default_factory=set)
    measurement_numbers: set[int] = field(default_factory=set)
    sizes: set[str] = field(default_factory=set)
    is_kit: bool = False
    kit_quantities: set[int] = field(default_factory=set)
    storage_gb: set[int] = field(default_factory=set)
    volume_ml: set[int] = field(default_factory=set)
    weight_g: set[float] = field(default_factory=set)
    voltage: set[str] = field(default_factory=set)
    frequency_hz: set[int] = field(default_factory=set)
    model_tokens: set[str] = field(default_factory=set)
    text_tokens: set[str] = field(default_factory=set)
    text_stems: set[str] = field(default_factory=set)


def _blank_spans(text: str, spans: list[tuple[int, int]]) -> str:
    if not spans:
        return text
    chars = list(text)
    for start, end in spans:
        for i in range(max(0, start), min(len(chars), end)):
            chars[i] = " "
    return "".join(chars)


def extract_product_spec(text: str, allow_single_letter_sizes: bool = False) -> ProductSpec:
    """Extrai atributos estruturados de um título de produto ou termo de busca."""
    spec = ProductSpec()
    clean = _sanitize_for_specs(text)
    if not clean:
        return spec

    consumed_spans: list[tuple[int, int]] = []

    # Remove "4 em 1" apenas da extração numérica/kit
    for m in _X_EM_1_RE.finditer(clean):
        consumed_spans.append(m.span())

    # 1. Kits / Combos / Multipacks
    if _KIT_WORD_RE.search(clean):
        spec.is_kit = True

    for m in _LEVE_PAGUE_RE.finditer(clean):
        spec.is_kit = True
        spec.kit_quantities.add(int(m.group(1)))
        consumed_spans.append(m.span())

    for m in _KIT_PREFIX_QTY_RE.finditer(clean):
        qty = int(m.group(1))
        if 2 <= qty <= 50:
            spec.is_kit = True
            spec.kit_quantities.add(qty)
            consumed_spans.append(m.span(1))

    for m in _MULTI_PACK_NOUN_RE.finditer(clean):
        qty = int(m.group(1))
        if 2 <= qty <= 50:
            spec.is_kit = True
            spec.kit_quantities.add(qty)
            consumed_spans.append(m.span())

    for m in _MULTIPLIER_PACK_RE.finditer(clean):
        mult = int(m.group(1))
        pack_size = int(m.group(2))
        if 2 <= mult <= 24 and pack_size >= 10:
            spec.is_kit = True
            spec.kit_quantities.add(mult)
            spec.counts.add(pack_size)
            consumed_spans.append(m.span())

    for m in _MULTIPLIER_MEASURE_RE.finditer(clean):
        mult = int(m.group(1))
        if 2 <= mult <= 24:
            spec.is_kit = True
            spec.kit_quantities.add(mult)
            consumed_spans.append(m.span(1))

    # 2. Medidas técnicas / físicas (armazenamento, volume, peso, voltagem, frequência)
    for m in _STORAGE_RE.finditer(clean):
        val = _parse_num(m.group(1))
        if val is not None and val > 0:
            unit = m.group(2)
            gb = int(round(val * 1000)) if unit == "tb" else int(round(val))
            spec.storage_gb.add(gb)
            if val.is_integer():
                spec.measurement_numbers.add(int(val))
            consumed_spans.append(m.span())

    for m in _VOLUME_RE.finditer(clean):
        val = _parse_num(m.group(1))
        if val is not None and val > 0:
            unit = m.group(2)
            ml = int(round(val)) if unit == "ml" else int(round(val * 1000))
            spec.volume_ml.add(ml)
            if val.is_integer():
                spec.measurement_numbers.add(int(val))
            consumed_spans.append(m.span())

    for m in _WEIGHT_RE.finditer(clean):
        val = _parse_num(m.group(1))
        if val is not None and val > 0:
            unit = m.group(2)
            if unit == "kg":
                grams = round(val * 1000.0, 3)
            elif unit == "mg":
                grams = round(val / 1000.0, 3)
            else:
                grams = round(val, 3)
            spec.weight_g.add(grams)
            if val.is_integer():
                spec.measurement_numbers.add(int(val))
            consumed_spans.append(m.span())

    for m in _VOLTAGE_RE.finditer(clean):
        tok = m.group(1)
        spec.voltage.add("110v" if tok == "127v" else tok)
        consumed_spans.append(m.span())

    for m in _FREQ_RE.finditer(clean):
        hz = int(m.group(1))
        spec.frequency_hz.add(hz)
        spec.measurement_numbers.add(hz)
        consumed_spans.append(m.span())

    # 3. Quantidades explícitas (50 unidades, 50un, c/ 50, pct 50, 50 fraldas...)
    rem_for_counts = _blank_spans(clean, consumed_spans)
    for m in _COUNT_SUFFIX_RE.finditer(rem_for_counts):
        qty = int(m.group(1))
        if qty > 0:
            spec.counts.add(qty)
            consumed_spans.append(m.span())

    rem_for_prefix = _blank_spans(clean, consumed_spans)
    for m in _COUNT_PREFIX_RE.finditer(rem_for_prefix):
        qty = int(m.group(1))
        if qty > 0:
            spec.counts.add(qty)
            consumed_spans.append(m.span())

    # 4. Tamanhos (multi-letra sempre; 1 letra P/M/G em contexto de tamanho/fralda/roupa)
    for m in _EXPLICIT_SIZE_RE.finditer(clean):
        spec.sizes.add(m.group(1))
    for m in _MULTI_SIZE_RE.finditer(clean):
        spec.sizes.add(m.group(1))

    if allow_single_letter_sizes or _has_sizing_context(clean):
        # Usa texto sem medidas (para não confundir "500 g" ou "2 m" com tamanho G/M)
        size_scan = _blank_spans(clean, consumed_spans)
        # Evita falsos positivos comuns de marcas/conectores (moto g, g pro, m.2, usb c)
        size_scan = re.sub(r"\b(?:moto\s+g|g\s+pro|m\s*\.?\s*2|serie\s+g)\b", " ", size_scan)
        for m in _SINGLE_SIZE_RE.finditer(size_scan):
            spec.sizes.add(m.group(1))

    # 5. Números inteiros soltos restantes (ex.: "50" em "Pom Pom XXG 50", "5" em "PlayStation 5")
    rem_for_bare = _blank_spans(clean, consumed_spans)
    for m in _BARE_INT_RE.finditer(rem_for_bare):
        val = int(m.group(1))
        if val > 0:
            spec.bare_numbers.add(val)

    # 6. Tokens de modelo e texto (a partir do texto restante sem medidas/contagens já consumidas)
    for tok in _TOKEN_RE.findall(rem_for_bare):
        if _is_model_token(tok):
            spec.model_tokens.add(tok)
            continue
        if tok.isdigit():
            continue
        if len(tok) < 2:
            continue
        if tok in _STOPWORDS_PT or tok in _UNIT_COUNT_WORDS or tok in _KIT_WORDS:
            continue
        if tok in _MULTI_LETTER_SIZES:
            continue
        if tok in ("tam", "tamanho", "c", "un", "und", "unid", "pct", "cx"):
            continue
        spec.text_tokens.add(tok)
        spec.text_stems.add(_stem_pt(tok))

    return spec


def _voltage_matches(required: set[str], candidate: set[str]) -> bool:
    if not candidate:
        return False
    if "bivolt" in candidate and required <= {"110v", "220v", "bivolt"}:
        return True
    return bool(required & candidate)


def _check_dimension_conflict(
    required: set, primary: set, secondary: set, fallback: set
) -> tuple[bool, bool]:
    """Retorna (has_conflict, is_satisfied) para uma dimensão de medida."""
    if not required:
        return (False, True)
    if primary and not (required <= primary):
        return (True, False)
    if not primary and secondary and not (required <= secondary):
        return (True, False)
    combined = primary | secondary
    if combined:
        return (False, required <= combined)
    if fallback:
        if not (required <= fallback):
            return (True, False)
        return (False, True)
    return (False, False)


def has_spec_conflict(query: str, title: str, url: str = "") -> bool:
    """
    Retorna True somente quando há conflito EXPLÍCITO entre a busca e o título/URL
    (ex.: kit indesejado, tamanho divergente, quantidade divergente, medida divergente).
    Usado para descartar URLs antigas salvas com título truncado sem penalizar títulos incompletos.
    """
    q_spec = extract_product_spec(query)
    allow_single = bool(q_spec.sizes) or _has_sizing_context(query)
    t_spec = extract_product_spec(title, allow_single_letter_sizes=allow_single)
    s_spec = extract_product_spec(extract_url_slug_text(url), allow_single_letter_sizes=allow_single)

    # Kit explícito quando a busca não pediu kit
    if not q_spec.is_kit and (t_spec.is_kit or s_spec.is_kit):
        return True

    # Conflito de kit quantity quando a busca pediu kit específico
    if q_spec.is_kit and q_spec.kit_quantities:
        cand_kit_q = t_spec.kit_quantities or s_spec.kit_quantities
        if cand_kit_q and not (q_spec.kit_quantities <= cand_kit_q):
            return True

    # Conflito de tamanho
    if q_spec.sizes:
        cand_sizes = t_spec.sizes or s_spec.sizes
        if cand_sizes and not (q_spec.sizes <= cand_sizes):
            return True

    # Conflito de quantidade explícita (tanto para busca com "unidades" quanto sem "unidades")
    expected_nums = q_spec.counts | q_spec.bare_numbers
    if expected_nums:
        cand_counts = t_spec.counts or s_spec.counts
        if q_spec.counts:
            if cand_counts and any(c not in q_spec.counts for c in cand_counts):
                return True
        else:
            # Busca com número solto (ex.: "Pom Pom XXG 50"): rejeita pacote explícito diferente (>= 2)
            if cand_counts and any(c >= 2 and c not in expected_nums for c in cand_counts):
                return True

    # Conflito de medidas técnicas
    for attr in ("storage_gb", "volume_ml", "weight_g", "frequency_hz"):
        req = getattr(q_spec, attr)
        if req:
            prim = getattr(t_spec, attr)
            sec = getattr(s_spec, attr)
            conflict, _ = _check_dimension_conflict(req, prim, sec, set())
            if conflict:
                return True

    if q_spec.voltage:
        cand_v = t_spec.voltage or s_spec.voltage
        if cand_v and not _voltage_matches(q_spec.voltage, cand_v):
            return True

    return False


def matches_product_query(
    query: str,
    title: Optional[str],
    url: str = "",
    content: str = "",
) -> bool:
    """
    Valida se um candidato (título + slug da URL + opcionalmente snippet) corresponde à busca:
    - Rejeita kits/multipacks quando a busca não pede kit (e valida quantidade do kit quando pede).
    - Valida quantidades com ou sem a palavra "unidades" (ex.: "Pom Pom XXG 50" vs 30/18).
    - Valida tamanhos com fronteira de palavra (XXG vs XG/G).
    - Valida medidas técnicas (GB/TB, ml/L, g/kg, voltagem, Hz).
    - Valida códigos de modelo e termos de marca/produto com fronteira de palavra.
    """
    q_spec = extract_product_spec(query)
    if (
        not q_spec.counts
        and not q_spec.bare_numbers
        and not q_spec.sizes
        and not q_spec.storage_gb
        and not q_spec.volume_ml
        and not q_spec.weight_g
        and not q_spec.voltage
        and not q_spec.frequency_hz
        and not q_spec.model_tokens
        and not q_spec.text_tokens
    ):
        return True

    allow_single = bool(q_spec.sizes) or _has_sizing_context(query)
    t_spec = extract_product_spec(title or "", allow_single_letter_sizes=allow_single)
    s_spec = extract_product_spec(extract_url_slug_text(url), allow_single_letter_sizes=allow_single)
    c_spec = (
        extract_product_spec(content, allow_single_letter_sizes=allow_single)
        if content
        else ProductSpec()
    )

    # 1. Rejeição automática de Kits / Multipacks
    if not q_spec.is_kit:
        if t_spec.is_kit or s_spec.is_kit:
            return False
    else:
        if not (t_spec.is_kit or s_spec.is_kit or c_spec.is_kit):
            return False
        if q_spec.kit_quantities:
            cand_kit_q = t_spec.kit_quantities or s_spec.kit_quantities or c_spec.kit_quantities
            if not cand_kit_q or not (q_spec.kit_quantities <= cand_kit_q):
                return False

    # 2. Tamanhos
    if q_spec.sizes:
        if t_spec.sizes and not (q_spec.sizes <= t_spec.sizes):
            return False
        if not t_spec.sizes and s_spec.sizes and not (q_spec.sizes <= s_spec.sizes):
            return False
        effective_sizes = t_spec.sizes | s_spec.sizes
        if not effective_sizes:
            effective_sizes = c_spec.sizes
            if effective_sizes and not (q_spec.sizes <= effective_sizes):
                return False
        if not (q_spec.sizes <= effective_sizes):
            return False

    # 3. Quantidades explícitas na busca (ex.: "50 unidades")
    if q_spec.counts:
        if t_spec.counts and any(c not in q_spec.counts for c in t_spec.counts):
            return False
        if not t_spec.counts and s_spec.counts and any(c not in q_spec.counts for c in s_spec.counts):
            return False

        primary_nums = t_spec.counts | t_spec.bare_numbers | s_spec.counts | s_spec.bare_numbers
        if not (q_spec.counts <= primary_nums):
            # Só usa snippet como apoio se o próprio snippet não trouxer contagem conflitante
            if c_spec.counts and any(c not in q_spec.counts for c in c_spec.counts):
                return False
            fallback_nums = primary_nums | c_spec.counts | c_spec.bare_numbers
            if not (q_spec.counts <= fallback_nums):
                return False

    # 4. Números inteiros soltos na busca (ex.: "Pom Pom XXG 50", "PlayStation 5", "iPhone 15")
    if q_spec.bare_numbers:
        expected_nums = q_spec.counts | q_spec.bare_numbers
        # Se o título/slug declara explicitamente uma quantidade de pacote (>= 2) divergente, rejeita
        if t_spec.counts and any(c >= 2 and c not in expected_nums for c in t_spec.counts):
            return False
        if (
            not t_spec.counts
            and s_spec.counts
            and any(c >= 2 and c not in expected_nums for c in s_spec.counts)
        ):
            return False

        primary_nums = (
            t_spec.counts
            | t_spec.bare_numbers
            | t_spec.measurement_numbers
            | s_spec.counts
            | s_spec.bare_numbers
            | s_spec.measurement_numbers
        )
        if not (q_spec.bare_numbers <= primary_nums):
            if c_spec.counts and any(c >= 2 and c not in expected_nums for c in c_spec.counts):
                return False
            fallback_nums = (
                primary_nums | c_spec.counts | c_spec.bare_numbers | c_spec.measurement_numbers
            )
            if not (q_spec.bare_numbers <= fallback_nums):
                return False

    # 5. Medidas técnicas (armazenamento, volume, peso, frequência, voltagem)
    for attr in ("storage_gb", "volume_ml", "weight_g", "frequency_hz"):
        req = getattr(q_spec, attr)
        if req:
            conflict, satisfied = _check_dimension_conflict(
                req,
                getattr(t_spec, attr),
                getattr(s_spec, attr),
                getattr(c_spec, attr),
            )
            if conflict or not satisfied:
                return False

    if q_spec.voltage:
        cand_v = t_spec.voltage or s_spec.voltage or c_spec.voltage
        if not _voltage_matches(q_spec.voltage, cand_v):
            return False

    # 6. Códigos de modelo alfanuméricos (ex.: kaf16a, nv2)
    if q_spec.model_tokens:
        cand_models = t_spec.model_tokens | s_spec.model_tokens | c_spec.model_tokens
        if not (q_spec.model_tokens <= cand_models):
            return False

    # 7. Termos textuais de marca/produto (com fronteira de palavra e plural simples PT-BR)
    if q_spec.text_tokens:
        cand_tokens = t_spec.text_tokens | s_spec.text_tokens | c_spec.text_tokens
        cand_stems = t_spec.text_stems | s_spec.text_stems | c_spec.text_stems
        matched = sum(
            1
            for tok in q_spec.text_tokens
            if tok in cand_tokens or _stem_pt(tok) in cand_stems
        )
        total = len(q_spec.text_tokens)
        if q_spec.model_tokens:
            min_needed = 1 if total <= 2 else max(1, math.ceil(total * 0.5))
        elif total <= 2:
            min_needed = total
        else:
            min_needed = max(2, math.ceil(total * 0.6))
        if matched < min_needed:
            return False

    return True


def keyword_matches_text(keyword: str, normalized_text: str) -> bool:
    """
    Corresponde uma keyword em texto já normalizado:
    - Para termos numéricos ou curtos (<= 3 chars, ex.: "50", "xg", "g"), exige fronteira de palavra.
    - Para termos maiores ou frases, aceita correspondência com fronteira inicial ou substring.
    """
    nkw = normalize_text(keyword)
    if not nkw:
        return False
    if " " not in nkw and (nkw.isdigit() or len(nkw) <= 3):
        return bool(re.search(rf"(?<![a-z0-9]){re.escape(nkw)}(?![a-z0-9])", normalized_text))
    return nkw in normalized_text


def build_variant_quoted_query(query: str) -> Optional[str]:
    """
    Gera uma variação da query com tokens críticos de variante (tamanho/quantidade/número)
    entre aspas para melhorar a precisão no SearXNG (ex.: 'Pom Pom "XXG" "50"').
    Retorna None se não houver tokens de variante para destacar.
    """
    clean = (query or "").strip()
    if not clean:
        return None
    spec = extract_product_spec(clean)
    highlight_tokens: set[str] = set()
    highlight_tokens.update(spec.sizes)
    highlight_tokens.update(str(c) for c in spec.counts)
    highlight_tokens.update(str(n) for n in spec.bare_numbers)
    if not highlight_tokens:
        return None

    parts = clean.split()
    quoted_parts: list[str] = []
    changed = False
    for part in parts:
        norm_part = normalize_text(part).strip("\"'()[]{}")
        if norm_part in highlight_tokens and not (part.startswith('"') and part.endswith('"')):
            quoted_parts.append(f'"{part}"')
            changed = True
        else:
            quoted_parts.append(part)
    if not changed:
        return None
    return " ".join(quoted_parts)
