from __future__ import annotations

import logging
from typing import Optional

import httpx

from price_watcher.config import Settings

logger = logging.getLogger(__name__)


class Notifier:
    """Despachante multi-canal 100% gratuito: Telegram, ntfy e Discord Webhook."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    @property
    def configured_channels(self) -> list[str]:
        channels: list[str] = []
        if self.settings.telegram_configured:
            channels.append("telegram")
        if self.settings.ntfy_configured:
            channels.append("ntfy")
        if self.settings.discord_configured:
            channels.append("discord")
        return channels

    async def send(
        self,
        client: httpx.AsyncClient,
        message: str,
        title: str = "Price Watcher BR",
        click_url: Optional[str] = None,
    ) -> dict[str, bool]:
        results: dict[str, bool] = {}

        if self.settings.telegram_configured:
            results["telegram"] = await self._send_telegram(client, message)

        if self.settings.ntfy_configured:
            results["ntfy"] = await self._send_ntfy(client, title, message, click_url)

        if self.settings.discord_configured:
            results["discord"] = await self._send_discord(client, title, message, click_url)

        if not results:
            logger.warning("Nenhum canal de notificação configurado. Mensagem: %s", message)

        return results

    async def _send_telegram(self, client: httpx.AsyncClient, message: str) -> bool:
        token = (self.settings.telegram_bot_token or "").strip()
        chat_ids = [
            c.strip() for c in str(self.settings.telegram_chat_id or "").split(",") if c.strip()
        ]
        if not token or not chat_ids:
            return False

        url = f"https://api.telegram.org/bot{token}/sendMessage"
        any_ok = False
        for chat_id in chat_ids:
            payload = {
                "chat_id": chat_id,
                "text": message,
                "disable_web_page_preview": False,
            }
            try:
                resp = await client.post(url, json=payload)
                if resp.status_code == 200:
                    any_ok = True
                else:
                    logger.error("Falha Telegram HTTP %s: %s", resp.status_code, resp.text[:300])
            except httpx.HTTPError as exc:
                logger.error("Erro de rede ao enviar Telegram: %s", exc)
        return any_ok

    async def _send_ntfy(
        self,
        client: httpx.AsyncClient,
        title: str,
        message: str,
        click_url: Optional[str] = None,
    ) -> bool:
        assert self.settings.ntfy_url and self.settings.ntfy_topic
        url = f"{self.settings.ntfy_url.rstrip('/')}/{self.settings.ntfy_topic.lstrip('/')}"
        headers = {
            "Title": title,
            "Priority": "high",
            "Tags": "moneybag,shopping_cart",
        }
        if click_url:
            headers["Click"] = click_url
        if self.settings.ntfy_token:
            headers["Authorization"] = f"Bearer {self.settings.ntfy_token}"
        try:
            resp = await client.post(url, content=message.encode("utf-8"), headers=headers)
            if 200 <= resp.status_code < 300:
                return True
            logger.error("Falha ntfy HTTP %s: %s", resp.status_code, resp.text[:300])
            return False
        except httpx.HTTPError as exc:
            logger.error("Erro de rede ao enviar ntfy: %s", exc)
            return False

    async def _send_discord(
        self,
        client: httpx.AsyncClient,
        title: str,
        message: str,
        click_url: Optional[str] = None,
    ) -> bool:
        assert self.settings.discord_webhook_url
        embed = {
            "title": title,
            "description": message,
            "color": 0x22C55E,
        }
        if click_url:
            embed["url"] = click_url
        try:
            resp = await client.post(self.settings.discord_webhook_url, json={"embeds": [embed]})
            if 200 <= resp.status_code < 300:
                return True
            logger.error("Falha Discord HTTP %s: %s", resp.status_code, resp.text[:300])
            return False
        except httpx.HTTPError as exc:
            logger.error("Erro de rede ao enviar Discord: %s", exc)
            return False
