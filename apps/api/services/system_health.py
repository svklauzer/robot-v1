from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from core.config import settings
from models.bot import Bot
from models.subscriber import Subscriber
from services.billing_service import BillingService
from services.htx_client import HTXClient
from services.okx_client import OKXClient
from services.net_guard import state as net_guard_state
from services.live_safety import LiveSafetyService
from services.market_connectivity import MarketConnectivityService
from services.revenue_metrics import RevenueMetricsService
from services.telegram_delivery_log import TelegramDeliveryLog


class SystemHealthService:
    """Build the owner-facing system health payload outside the FastAPI route.

    (#bury-cascade-2026-12-28) Без сигналов каскада, арбитража, сверки направленного
    контура, переключателя бирж и ML — эти контуры удалены."""

    def summary(self, db: Session, *, loops: dict[str, Any] | None = None, market_symbol: str = "BTC/USDT") -> dict[str, Any]:
        bot = db.query(Bot).filter(Bot.name == "Main Robot").first()

        subscriber_counts = {
            "active": db.query(Subscriber).filter(Subscriber.status == "active").count(),
            "expired": db.query(Subscriber).filter(Subscriber.status == "expired").count(),
            "blocked": db.query(Subscriber).filter(Subscriber.status == "blocked").count(),
        }
        production_blockers = settings.production_blockers()

        return {
            "api": {
                "ok": True,
                "env": settings.APP_ENV,
                "mode": settings.ROBOT_MODE,
            },
            "bot": {
                "id": bot.id if bot else None,
                "name": bot.name if bot else None,
                "status": bot.status if bot else None,
                "mode": bot.mode if bot else None,
            },
            "loops": loops or {},
            "market": MarketConnectivityService().check(market_symbol),
            # (#okx-satellite-2026-09-02) Активная биржа торгует, но видимость
            # обеих полезна независимо от переключения (готовность к switch,
            # диагностика заранее). ACTIVE_EXCHANGE решает, кто торгует —
            # не какая биржа видна на этой странице.
            "active_exchange": settings.active_exchange,
            # (#htx-outage-2026-07-26) Состояние размыкателя биржи: видно, что
            # биржа признана недоступной, на каком хосте сейчас и когда будет
            # проба. Без этого недоступность биржи выглядела как «сервис упал».
            "exchange_circuit": {
                "htx": HTXClient.circuit_state(),
                "okx": OKXClient.circuit_state(),
            },
            # (#egress-guard-2026-07-26) Резолвится ли вообще исходящая сеть.
            # В инциденте 26.07 одновременно легли HTX и Kraken — это признак
            # проблемы egress/DNS ДЦ, а не конкретной биржи.
            "egress": net_guard_state(),
            "subscribers": subscriber_counts,
            "telegram_delivery": TelegramDeliveryLog().summary(db, hours=24),
            "payments": BillingService().summary(db),
            "revenue": RevenueMetricsService().summary(db),
            "live_safety": LiveSafetyService().snapshot(db=db, bot=bot),
            "production_readiness": {
                "ready": len(production_blockers) == 0,
                "blockers": production_blockers,
                "live_enabled": settings.is_live_enabled,
            },
        }
