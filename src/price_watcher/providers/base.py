from __future__ import annotations

import asyncio
from collections import defaultdict
from typing import Optional

import httpx

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
}

_BLOCK_HTML_MARKERS = (
    "cf-browser-verification",
    "cf-challenge",
    "challenge-platform",
    "just a moment...",
    "attention required! | cloudflare",
    "captcha",
    "are you a human",
    "verify you are human",
    "robot check",
    "validatecaptcha",
    "datadome",
    "perimeterx",
    "access denied",
    "account-verification",
    "/buyer/login",
)


class DomainLimiter:
    """Garante no máximo 1 requisição simultânea por domínio para evitar rajadas."""

    def __init__(self) -> None:
        self._locks: dict[str, asyncio.Semaphore] = defaultdict(lambda: asyncio.Semaphore(1))

    def for_domain(self, domain: str) -> asyncio.Semaphore:
        return self._locks[domain.lower()]


def build_http_client(timeout_seconds: float = 20.0) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=httpx.Timeout(timeout_seconds),
        follow_redirects=True,
        headers=DEFAULT_HEADERS,
    )


def detect_block_reason(status_code: int, body: str, final_url: str = "") -> Optional[str]:
    """Detecta bloqueio HTTP ou página de desafio anti-bot/login sem tentar burlar."""
    if status_code == 429:
        return "HTTP 429 (Too Many Requests - rate limit)"
    if status_code in (401, 403, 503):
        lower_body = (body or "")[:8000].lower()
        if any(m in lower_body for m in _BLOCK_HTML_MARKERS) or status_code in (401, 403):
            return f"HTTP {status_code} (bloqueio/anti-bot da loja)"

    lower_url = (final_url or "").lower()
    if any(tok in lower_url for tok in ("/login", "/buyer/login", "captcha", "challenge")):
        return f"Redirecionado para verificação/login ({final_url})"

    lower_head = (body or "")[:12000].lower()
    for marker in _BLOCK_HTML_MARKERS:
        if marker in lower_head:
            # Evita falso positivo em páginas normais que citam 'captcha' apenas em script de formulário
            if marker == "captcha" and "<title>" in lower_head and "captcha" not in lower_head.split("</title>")[0]:
                continue
            return f"Desafio anti-bot/verificação detectado ({marker})"

    return None
