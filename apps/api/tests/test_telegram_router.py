"""Доставка в каналы (#donchian-signals-2026-12-28): сбой сети не бросает
исключение в цикл, неуказанный канал — пропуск, а не ошибка."""
import asyncio

from core.config import settings
from services.telegram_router import TelegramRouter, vip_cta


class FailingSender:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, message_type="message", reply_markup=None):
        self.sent.append((chat_id, message_type))
        return {"ok": False, "chat_id": chat_id, "error": "ConnectTimeout: ConnectTimeout('')"}

    async def send_owner_alert(self, title, body):
        return {"ok": True}


def test_vip_timeout_is_returned_not_raised(monkeypatch):
    monkeypatch.setattr(settings, "TELEGRAM_VIP_SIGNALS_CHAT_ID", -100500, raising=False)
    router = TelegramRouter()
    router.sender = FailingSender()

    result = asyncio.run(router.publish_vip("text", "donchian_entry"))

    assert result["ok"] is False
    assert "ConnectTimeout" in result["error"]
    assert router.sender.sent == [(-100500, "donchian_entry")]


def test_unconfigured_channel_is_skipped_without_sending(monkeypatch):
    monkeypatch.setattr(settings, "TELEGRAM_FREE_SIGNALS_CHAT_ID", 0, raising=False)
    router = TelegramRouter()
    router.sender = FailingSender()

    result = asyncio.run(router.publish_free("text", "donchian_free_entry"))

    assert result["ok"] is False and result["skipped"] is True
    assert router.sender.sent == []


def test_cta_leads_into_the_bot_funnel(monkeypatch):
    monkeypatch.setattr(settings, "TELEGRAM_BOT_USERNAME", "@finmt_bot", raising=False)
    assert vip_cta("👉 VIP") == "👉 VIP: https://t.me/finmt_bot?start=vip"
    monkeypatch.setattr(settings, "TELEGRAM_BOT_USERNAME", "", raising=False)
    assert "/plans" in vip_cta("👉 VIP")
