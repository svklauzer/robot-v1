"""Доставка в Telegram: владелец и каналы VIP/FREE.

(#donchian-signals-2026-12-28) Сигналы каскада — класс A+/A/B/C, уверенность,
TP1/TP2, тизер по классу — удалены вместе с каскадом. Каналы получают сделки
книг Дончиана: текст собирает services/donchian_signals.py, отчёты —
services/report_service.py, здесь только доставка. Неуказанный канал (id 0)
не ошибка отправки, а пропуск: сообщения в никуда не копятся в журнале
доставки и не будят владельца алертами.
"""
from core.config import settings
from services.signal_broadcaster import SignalBroadcaster


def vip_cta(prefix: str) -> str:
    """(#free-cta-2026-07-11) Единый призыв для FREE-канала: deep-link в бота
    (start=vip). Приватный VIP-канал по юзернейму недоступен не-участникам,
    поэтому ведём в воронку бота; без юзернейма бота — команда /plans."""
    bot_username = (settings.TELEGRAM_BOT_USERNAME or "").lstrip("@")
    if bot_username:
        return f"{prefix}: https://t.me/{bot_username}?start=vip"
    return f"{prefix} — напишите боту команду /plans"


class TelegramRouter:
    def __init__(self):
        self.sender = SignalBroadcaster()

    async def _publish(self, chat_id, text: str, label: str) -> dict:
        if not chat_id:
            return {"ok": False, "skipped": True, "error": "chat_not_configured"}
        result = await self.sender.send_message(chat_id, text, message_type=label)
        return result or {"ok": False, "error": "no_result"}

    async def publish_vip(self, text: str, label: str) -> dict:
        """Сообщение в VIP-канал. Сбой сети не бросает исключение: он в журнале
        доставки, повтор — воркером доставки."""
        return await self._publish(settings.TELEGRAM_VIP_SIGNALS_CHAT_ID, text, label)

    async def publish_free(self, text: str, label: str) -> dict:
        return await self._publish(settings.TELEGRAM_FREE_SIGNALS_CHAT_ID, text, label)

    async def owner_alert(self, title: str, body: str):
        return await self.sender.send_owner_alert(title, body)

    def _vip_cta(self, prefix: str) -> str:
        return vip_cta(prefix)
