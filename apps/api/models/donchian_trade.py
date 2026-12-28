"""DonchianTrade — закрытые сделки книг Дончиана, по строке на сделку
(#donchian-review-2026-12-28).

Строка книги (grid_state) пишется каждый тик и держит последние 500 сделок:
на 1h и младших ТФ старые сделки терялись, а вместе с ними — материал для
разбора live (цены и причины выхода, исполнение, монеты). Здесь сделка
пишется один раз при закрытии и не переписывается."""
from sqlalchemy import JSON, DateTime, Float, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from core.db import Base


class DonchianTrade(Base):
    __tablename__ = "donchian_trades"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tf: Mapped[str] = mapped_column(String(8), index=True, nullable=False)
    symbol: Mapped[str] = mapped_column(String(40), index=True, nullable=False)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    mode: Mapped[str] = mapped_column(String(12), index=True, nullable=False)
    reason: Mapped[str | None] = mapped_column(String(40), nullable=True)
    opened_at: Mapped[str | None] = mapped_column(String(40), nullable=True)
    closed_at: Mapped[str] = mapped_column(String(40), index=True, nullable=False)
    r: Mapped[float | None] = mapped_column(Float, nullable=True)
    pnl_usdt: Mapped[float | None] = mapped_column(Float, nullable=True)
    record: Mapped[dict] = mapped_column(JSON, nullable=False)
    created_at: Mapped[str] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=True)
