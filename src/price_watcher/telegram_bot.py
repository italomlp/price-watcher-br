from __future__ import annotations

import asyncio
import logging
import re
from typing import Optional

import httpx

from price_watcher.config import Settings
from price_watcher.engine import PriceWatchEngine
from price_watcher.evaluator import format_brl
from price_watcher.models import WatchCreate, WatchMode
from price_watcher.parser import parse_brl_price
from price_watcher.providers.base import build_http_client
from price_watcher.storage import Storage

logger = logging.getLogger(__name__)


def parse_buscar_command(args_text: str) -> WatchCreate:
    """
    Formato:
      /buscar 2999 | PlayStation 5 Slim | ean=0711719577294 | min=2000 | excluir=capa,usado
    """
    parts = [p.strip() for p in args_text.split("|") if p.strip()]
    if len(parts) < 2:
        raise ValueError(
            "Uso: /buscar <preco_alvo> | <nome ou codigo> [| min=valor] [| ean=codigo] [| excluir=a,b]"
        )

    target = parse_brl_price(parts[0])
    if target is None:
        raise ValueError(f"Preço alvo inválido: {parts[0]}")

    query = parts[1]
    ean: Optional[str] = None
    min_price = None
    include_kw: list[str] = []
    exclude_kw: list[str] = []

    if re.fullmatch(r"\d{8,14}", query):
        ean = query

    for extra in parts[2:]:
        if "=" not in extra:
            continue
        k, v = extra.split("=", 1)
        key = k.strip().lower()
        val = v.strip()
        if key == "min":
            min_price = parse_brl_price(val)
        elif key == "ean":
            ean = val
        elif key in ("excluir", "exclude"):
            exclude_kw = [x.strip() for x in val.split(",") if x.strip()]
        elif key in ("incluir", "include"):
            include_kw = [x.strip() for x in val.split(",") if x.strip()]

    return WatchCreate(
        name=query[:120],
        mode=WatchMode.SEARCH,
        query_or_url=query,
        ean=ean,
        target_price=target,
        min_price=min_price,
        include_keywords=include_kw,
        exclude_keywords=exclude_kw,
    )


def parse_url_command(args_text: str) -> WatchCreate:
    """Formato: /url <preco_alvo> <https://...> [nome opcional]"""
    tokens = args_text.strip().split(maxsplit=2)
    if len(tokens) < 2:
        raise ValueError("Uso: /url <preco_alvo> <https://link-do-produto> [nome]")
    target = parse_brl_price(tokens[0])
    if target is None:
        raise ValueError(f"Preço alvo inválido: {tokens[0]}")
    url = tokens[1].strip()
    if not url.startswith(("http://", "https://")):
        raise ValueError("A URL deve começar com http:// ou https://")
    name = tokens[2].strip() if len(tokens) > 2 else url[:80]
    return WatchCreate(
        name=name,
        mode=WatchMode.URL,
        query_or_url=url,
        target_price=target,
    )


class TelegramBotRunner:
    """Bot interativo leve via long polling, restrito ao TELEGRAM_CHAT_ID configurado."""

    def __init__(
        self,
        settings: Settings,
        storage: Storage,
        engine: PriceWatchEngine,
    ) -> None:
        self.settings = settings
        self.storage = storage
        self.engine = engine
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._offset = 0

    @property
    def enabled(self) -> bool:
        return self.settings.telegram_configured and self.settings.telegram_bot_polling

    def start(self) -> None:
        if not self.enabled:
            return
        if self._task is None or self._task.done():
            self._stop_event.clear()
            self._task = asyncio.create_task(self._poll_loop(), name="price-watcher-telegram-bot")
            logger.info("Telegram Bot polling iniciado.")

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def handle_command(self, text: str, client: httpx.AsyncClient) -> str:
        raw = (text or "").strip()
        if not raw.startswith("/"):
            return "Envie /ajuda para ver os comandos disponíveis."

        parts = raw.split(maxsplit=1)
        cmd = parts[0].split("@")[0].lower()
        args = parts[1].strip() if len(parts) > 1 else ""

        if cmd in ("/start", "/help", "/ajuda"):
            return (
                "🤖 Price Watcher BR (0 Custo)\n\n"
                "Comandos:\n"
                "• /buscar <alvo> | <nome ou EAN> [| min=valor] [| excluir=capa,usado]\n"
                "• /url <alvo> <https://...> [nome]\n"
                "• /listar — lista produtos monitorados\n"
                "• /checar [id] — força verificação agora\n"
                "• /pausar <id> / /retomar <id>\n"
                "• /remover <id>\n"
                "• /status — saúde dos domínios e provedores"
            )

        if cmd == "/buscar":
            try:
                create_data = parse_buscar_command(args)
                watch = self.storage.create_watch(create_data)
                return (
                    f"✅ Busca #{watch.id} criada!\n"
                    f"🔎 {watch.query_or_url}\n"
                    f"🎯 Alvo: {format_brl(watch.target_price)}\n"
                    f"Envie /checar {watch.id} para rodar agora."
                )
            except ValueError as exc:
                return f"❌ {exc}"

        if cmd == "/url":
            try:
                create_data = parse_url_command(args)
                watch = self.storage.create_watch(create_data)
                return (
                    f"✅ URL #{watch.id} adicionada!\n"
                    f"📦 {watch.name}\n"
                    f"🎯 Alvo: {format_brl(watch.target_price)}\n"
                    f"Envie /checar {watch.id} para testar agora."
                )
            except ValueError as exc:
                return f"❌ {exc}"

        if cmd == "/listar":
            watches = self.storage.list_watches()
            if not watches:
                return "Nenhum produto cadastrado ainda. Use /buscar ou /url."
            lines = ["📋 Produtos Monitorados:"]
            for w in watches:
                state = "🟢" if w.enabled else "⏸️"
                price_str = format_brl(w.last_price) if w.last_price else "sem preço"
                store_str = f" ({w.last_store})" if w.last_store else ""
                lines.append(
                    f"{state} #{w.id} [{w.mode.value}] {w.name}\n"
                    f"   Alvo: {format_brl(w.target_price)} | Atual: {price_str}{store_str}"
                )
            return "\n".join(lines)

        if cmd == "/checar":
            if args.isdigit():
                watch = self.storage.get_watch(int(args))
                if not watch:
                    return f"❌ Watch #{args} não encontrado."
                summary = await self.engine.check_watch(
                    watch, client=client, force_discovery=True, respect_backoff=False
                )
                if summary.best_offer:
                    return (
                        f"🔎 #{watch.id} {watch.name}\n"
                        f"💰 Melhor preço: {format_brl(summary.best_offer.price)} ({summary.best_offer.store})\n"
                        f"🔗 {summary.best_offer.url}"
                    )
                err = f" ({summary.errors[0]})" if summary.errors else ""
                return f"ℹ️ #{watch.id} {watch.name}: status {summary.status.value}{err}"

            summaries = await self.engine.check_all_enabled(force_discovery=False)
            return f"✅ Checagem concluída para {len(summaries)} item(ns) ativo(s)."

        if cmd in ("/pausar", "/retomar") and args.isdigit():
            enabled = cmd == "/retomar"
            updated = self.storage.set_watch_enabled(int(args), enabled)
            if not updated:
                return f"❌ Watch #{args} não encontrado."
            return f"{'▶️ Retomado' if enabled else '⏸️ Pausado'}: #{updated.id} {updated.name}"

        if cmd == "/remover" and args.isdigit():
            deleted = self.storage.delete_watch(int(args))
            return f"🗑️ Watch #{args} removido." if deleted else f"❌ Watch #{args} não encontrado."

        if cmd == "/status":
            health = self.storage.list_domain_health()
            blocked = [h for h in health if h.consecutive_failures > 0]
            lines = [
                "📊 Status do Sistema:",
                f"• Watches ativos: {len(self.storage.list_watches(only_enabled=True))}",
                f"• SearXNG: {'ativo' if self.settings.searxng_enabled else 'desativado'} ({self.settings.searxng_url})",
                f"• Mercado Livre API: {'configurada' if self.settings.ml_configured else 'não configurada'}",
            ]
            if blocked:
                lines.append("\n⚠️ Domínios com falhas/bloqueio recente:")
                for h in blocked[:8]:
                    lines.append(f"  - {h.domain}: {h.last_status.value} ({h.consecutive_failures}x)")
            else:
                lines.append("• Todos os domínios saudáveis.")
            return "\n".join(lines)

        return "Comando não reconhecido. Envie /ajuda para ver os comandos."

    def _allowed_chat_ids(self) -> set[str]:
        raw = str(self.settings.telegram_chat_id or "")
        return {part.strip() for part in raw.split(",") if part.strip()}

    async def process_update(
        self,
        update: dict,
        client: httpx.AsyncClient,
        base_url: str,
    ) -> bool:
        self._offset = int(update["update_id"]) + 1
        msg = update.get("message") or {}
        chat_id = str((msg.get("chat") or {}).get("id") or "").strip()
        text = (msg.get("text") or "").strip()
        if not text:
            return False

        allowed_chats = self._allowed_chat_ids()
        if chat_id not in allowed_chats:
            logger.warning(
                "Mensagem ignorada no Telegram: chat_id=%s não autorizado "
                "(TELEGRAM_CHAT_ID configurado=%s). Se este for o seu chat, atualize "
                "TELEGRAM_CHAT_ID=%s.",
                chat_id,
                self.settings.telegram_chat_id,
                chat_id,
            )
            return False

        reply = await self.handle_command(text, client)
        send_resp = await client.post(
            f"{base_url}/sendMessage",
            json={"chat_id": chat_id, "text": reply},
        )
        if send_resp.status_code != 200:
            logger.error(
                "Falha ao enviar resposta no Telegram HTTP %s: %s",
                send_resp.status_code,
                send_resp.text[:300],
            )
            return False
        return True

    async def _poll_loop(self) -> None:
        token = (self.settings.telegram_bot_token or "").strip()
        base_url = f"https://api.telegram.org/bot{token}"

        async with build_http_client(timeout_seconds=35.0) as client:
            while not self._stop_event.is_set():
                try:
                    resp = await client.get(
                        f"{base_url}/getUpdates",
                        params={"offset": self._offset, "timeout": 25},
                    )
                    if resp.status_code != 200:
                        logger.warning(
                            "Telegram getUpdates retornou HTTP %s: %s",
                            resp.status_code,
                            resp.text[:300],
                        )
                        await asyncio.sleep(5)
                        continue
                    data = resp.json()
                    for update in data.get("result") or []:
                        await self.process_update(update, client, base_url)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("Erro no polling do Telegram: %s", exc)
                    await asyncio.sleep(5)
