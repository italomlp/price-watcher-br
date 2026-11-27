from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from typing import Optional

from price_watcher.models import Offer, WatchItem, utcnow
from price_watcher.parser import matches_filters
from price_watcher.storage import Storage


def format_brl(value: Decimal) -> str:
    """Formata Decimal no padrão brasileiro: R$ 1.299,90."""
    q = value.quantize(Decimal("0.01"))
    s = f"{q:,.2f}"
    return "R$ " + s.replace(",", "X").replace(".", ",").replace("X", ".")


@dataclass
class AlertDecision:
    should_alert: bool
    reason: str
    best_offer: Optional[Offer] = None
    message: Optional[str] = None


class AlertEvaluator:
    def __init__(self, storage: Storage) -> None:
        self.storage = storage

    def select_best_offer(self, watch: WatchItem, offers: list[Offer]) -> Optional[Offer]:
        """Filtra ofertas válidas em estoque e escolhe a melhor (prioriza preço confirmado sobre snippet)."""
        valid = [o for o in offers if o.in_stock and matches_filters(o, watch)]
        if not valid:
            return None
        confirmed = [o for o in valid if not o.is_snippet_hint]
        pool = confirmed or valid
        return min(pool, key=lambda o: o.price)

    def evaluate(self, watch: WatchItem, offers: list[Offer]) -> AlertDecision:
        best = self.select_best_offer(watch, offers)
        if best is None:
            return AlertDecision(should_alert=False, reason="nenhuma_oferta_valida")

        if best.price > watch.target_price:
            return AlertDecision(
                should_alert=False,
                reason="acima_do_alvo",
                best_offer=best,
            )

        last_alert = self.storage.get_last_alert(watch.id, alert_type="price_target")
        now = utcnow()
        if last_alert is not None:
            cooldown_limit = last_alert.sent_at + timedelta(hours=watch.cooldown_hours)
            within_cooldown = now < cooldown_limit
            # Só reenvia dentro do cooldown se o preço cair abaixo do último valor alertado
            if within_cooldown and last_alert.price is not None and best.price >= last_alert.price:
                return AlertDecision(
                    should_alert=False,
                    reason="cooldown_ativo",
                    best_offer=best,
                )

        diff = watch.target_price - best.price
        hint_tag = " (estimado via snippet de busca — confirme no link)" if best.is_snippet_hint else ""
        lines = [
            f"🎯 ALERTA DE PREÇO: {watch.name}",
            f"💰 Preço encontrado: {format_brl(best.price)}{hint_tag}",
            f"🏷️ Seu alvo: {format_brl(watch.target_price)}"
            + (f" (economia extra de {format_brl(diff)})" if diff > 0 else ""),
            f"🏪 Loja: {best.store}",
            f"📦 Produto: {best.title}",
            f"🔗 {best.url}",
        ]
        return AlertDecision(
            should_alert=True,
            reason="alvo_atingido",
            best_offer=best,
            message="\n".join(lines),
        )
