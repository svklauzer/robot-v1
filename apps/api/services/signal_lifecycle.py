import asyncio

from models.signal import Signal
from sqlalchemy.orm.attributes import flag_modified
from services.market_data import MarketDataService
from services.signal_broadcaster import SignalBroadcaster
from services.telegram_router import TelegramRouter
from datetime import datetime, timezone
from services.execution_engine import ExecutionEngine
from services.decision_event_service import DecisionEventService
from services.exit_policy import ExitPolicyService
from services.ml_trade_logger import MLTradeLogger
# from services.trade_outcome_logger import TradeOutcomeLogger
from services.signal_freshness import SignalFreshnessService
from services.market_routing import from_payload as route_from_payload

from core.decision_codes import (
    DECISION_POSITION_OPENED,
    DECISION_POSITION_ALREADY_OPEN,
    DECISION_TRADE_PLAN_REJECTED,
    DECISION_TP1_REACHED,
    DECISION_TP2_REACHED,
    DECISION_STOP_LOSS,
    DECISION_BREAKEVEN_STOP,
    DECISION_SIGNAL_EXPIRED,
)

from core.config import settings

from models.bot import Bot
from models.position import Position
from services.orderbook_analyzer import OrderBookAnalyzer
from services.orderbook_feed import ORDERBOOK_STORE


def _depth_flow_against(signal, side: str) -> bool:
    """CVD из стакана развернулся против позиции → ускорить выход. Без движка
    или без свежих данных — False (поведение как раньше)."""
    if not bool(getattr(settings, "ENABLE_ORDERBOOK_ENGINE", False)):
        return False
    if not bool(getattr(settings, "OB_ACCELERATE_EXITS", True)):
        return False
    try:
        snap = ORDERBOOK_STORE.snapshot(signal.symbol)
        if snap and snap.get("age_sec", 1e9) > float(getattr(settings, "OB_DATA_MAX_AGE_SEC", 15.0)):
            snap = None
        sig = OrderBookAnalyzer.analyze(snap, levels=int(getattr(settings, "OB_DEPTH_LEVELS", 10)))
        # Греем LiquidityGuard спредом удерживаемой позиции (для подавления
        # софт-выходов на спайке спреда в exit_policy).
        try:
            from services.liquidity_guard import LIQUIDITY_GUARD
            if sig and sig.spread_pct is not None:
                LIQUIDITY_GUARD.observe_bps(signal.symbol, sig.spread_pct * 100.0)
        except Exception:
            pass
        return OrderBookAnalyzer.flow_against(
            side, sig,
            cvd_exit_ratio=float(getattr(settings, "OB_CVD_EXIT_RATIO", 0.6)),
            min_trades=int(getattr(settings, "OB_CVD_MIN_TRADES", 15)),
        )
    except Exception:
        return False


class SignalLifecycleManager:
    def __init__(self):
        # (#okx-satellite-exchange-routing-2026-09-02) НЕ держим общий
        # MarketDataService/ExitPolicyService на все сигналы: process_signal/
        # _process_signal_core конструируют их ЛОКАЛЬНО, под биржу КОНКРЕТНОГО
        # signal.exchange — иначе все открытые сигналы ведутся под одним
        # клиентом, который следует за текущим ACTIVE_EXCHANGE, а не за тем,
        # где каждый из них реально открыт.
        self.broadcast = SignalBroadcaster()
        self.router = TelegramRouter()
        self.decisions = DecisionEventService()
        # self.outcome_logger = TradeOutcomeLogger()
        self.freshness = SignalFreshnessService()

    def _market_type(self, signal: Signal) -> str:
        """Рынок ЭТОЙ сделки, зафиксированный при входе."""
        return route_from_payload(signal.plan_json, signal.symbol, signal.side).market_type

    def _equity_usdt(self, db=None, bot=None) -> float | None:
        """Тот же источник эквити, что у сайзинга в robot_loop и у риск-лимитов:
        в live — свободный баланс плюс маржа собственных позиций робота
        (#manual-orders-2026-09-16). None — в live баланс не прочитан или пуст:
        входить не из чего (#no-paper-equity-in-live-2026-09-17)."""
        live = False
        try:
            from services.live_executor import LIVE_EXECUTOR

            live = LIVE_EXECUTOR.is_live()
            robot_margin = 0.0
            if db is not None and bot is not None and live:
                from services.exposure_guard import ExposureGuard

                robot_margin = ExposureGuard().live_position_margin(db, bot.id)
            value = LIVE_EXECUTOR.effective_equity_usdt(robot_margin_usdt=robot_margin, strict=True)
            if live and not value:
                return None
            return float(value)
        except Exception:  # noqa: BLE001
            if live:
                return None
            return float(getattr(settings, "RISK_EQUITY_USDT", 950.0))

    def _signal_age_sec(self, lifecycle: dict | None) -> float | None:
        if not isinstance(lifecycle, dict):
            return None
        first_seen_at = lifecycle.get("first_seen_at")
        if not first_seen_at:
            return None
        try:
            ts = datetime.fromisoformat(str(first_seen_at).replace("Z", "+00:00"))
            return max((datetime.now(timezone.utc) - ts).total_seconds(), 0.0)
        except Exception:
            return None

    def _get_open_position_for_signal(self, db, signal: Signal):
        return (
            db.query(Position)
            .filter(
                Position.signal_id == signal.id,
                Position.status == "open",
            )
            .order_by(Position.id.desc())
            .first()
        )

    def _get_latest_position_for_signal(self, db, signal: Signal):
        return (
            db.query(Position)
            .filter(Position.signal_id == signal.id)
            .order_by(Position.id.desc())
            .first()
        )


    def _fallback_closed_net_pnl(self, db, signal: Signal, exit_price: float, reason: str):
        plan = self._signal_plan_payload(signal) or {}

        if reason == "tp2_reached":
            value = (
                signal.net_pnl_tp2
                if signal.net_pnl_tp2 is not None
                else plan.get("net_pnl_tp2")
            )
            if value is not None:
                return value

        if reason == "stop_loss":
            value = (
                signal.net_pnl_stop
                if signal.net_pnl_stop is not None
                else plan.get("net_pnl_stop")
            )
            if value is not None:
                return value

        if reason == "breakeven_stop":
            return 0.0

        position = self._get_latest_position_for_signal(db, signal)

        if position:
            entry_price = float(position.entry_price)
            qty = float(position.qty)
            side = position.side.lower()

            if side == "long":
                return round((float(exit_price) - entry_price) * qty, 6)

            return round((entry_price - float(exit_price)) * qty, 6)

        return None        

    def _update_open_position_mark(self, db, signal: Signal, price: float):
        position = self._get_open_position_for_signal(db, signal)

        if not position:
            return

        entry_price = float(position.entry_price)
        qty = float(position.qty)
        side = position.side.lower()

        position.mark_price = round(price, 6)

        if side == "long":
            pnl = (price - entry_price) * qty
        else:
            pnl = (entry_price - price) * qty

        position.unrealized_pnl = round(pnl, 6)

        db.flush()

    def _signal_plan_payload(self, signal: Signal):
        plan = signal.plan_json or {}

        if not plan and signal.qty is None:
            return None

        return {
            "qty": signal.qty if signal.qty is not None else plan.get("qty"),
            "required_margin": signal.required_margin if signal.required_margin is not None else plan.get("required_margin"),
            "net_rr_tp1": signal.net_rr_tp1 if signal.net_rr_tp1 is not None else plan.get("net_rr_tp1"),
            "net_rr_tp2": signal.net_rr_tp2 if signal.net_rr_tp2 is not None else plan.get("net_rr_tp2"),
            "net_pnl_tp1": signal.net_pnl_tp1 if signal.net_pnl_tp1 is not None else plan.get("net_pnl_tp1"),
            "net_pnl_tp2": signal.net_pnl_tp2 if signal.net_pnl_tp2 is not None else plan.get("net_pnl_tp2"),
            "net_pnl_stop": signal.net_pnl_stop if signal.net_pnl_stop is not None else plan.get("net_pnl_stop"),
            "is_valid": plan.get("is_valid"),
            "reject_reason": plan.get("reject_reason"),
        }

    def _sync_open_position_with_signal_plan(self, db, signal: Signal, price: float):
        """
        Signal.plan_json / signal.qty — главный источник размера сделки.
        ExecutionEngine может пересчитать qty заново, поэтому после открытия
        синхронизируем открытую paper-position с сохранённым TradePlan.
        """
        position = self._get_open_position_for_signal(db, signal)

        if not position:
            return None

        if signal.qty is not None:
            position.qty = float(signal.qty)

        position.mark_price = round(float(price), 6)

        entry_price = float(position.entry_price)
        qty = float(position.qty)
        side = position.side.lower()

        if side == "long":
            pnl = (float(price) - entry_price) * qty
        else:
            pnl = (entry_price - float(price)) * qty

        position.unrealized_pnl = round(pnl, 6)

        db.flush()
        return position

    async def process_open_signals(self, db, bot):
        await self.expire_stale_signals(db, bot)

        signals = (
            db.query(Signal)
            .filter(
                Signal.bot_id == bot.id,
                Signal.status.in_(["published", "opened", "tp1", "breakeven"])
            )
            .order_by(Signal.id.asc())
            .all()
        )

        for signal in signals:
            await self.process_signal(db, bot, signal)
            await self._sync_exchange_stop(db, signal)

    async def _sync_exchange_stop(self, db, signal: Signal) -> None:
        """(#exchange-stop-2026-09-16) После прохода — привести стоп на бирже к
        итогу прохода: вход, перенос стопа, частичное закрытие, закрытие. live —
        настоящие ордера; dry_run — та же сверка без запросов к бирже
        (#dry-run-parity-2026-09-16); off — выходит до запросов к БД."""
        try:
            from services.exchange_stop import ExchangeStopService, stops_mode

            if stops_mode() is None:
                return
            position = self._get_open_position_for_signal(db, signal)
            state = (signal.plan_json or {}).get("exchange_stop") or {}
            if position is None and not state.get("order_id"):
                return
            price = None
            if position is not None and getattr(position, "mark_price", None):
                price = float(position.mark_price)
            await ExchangeStopService().sync(db, signal, position, price=price,
                                             alert=self.router.owner_alert)
        except Exception as exc:  # noqa: BLE001 — ведение позиций важнее страховки
            print(f"[EXCHANGE STOP] sync skipped for #{getattr(signal, 'id', '?')}: "
                  f"{type(exc).__name__}: {exc}")

    async def process_signal(self, db, bot: Bot, signal: Signal):
        """Боевой путь: цена из живого снэпшота рынка.

        Ведение читает у снимка ровно одно поле — last. `snapshot()` ради него
        тянул ещё и 200 свечей 5m, то есть два блокирующих HTTP на сигнал; при
        нескольких открытых позициях и цикле в 10 с это держало event loop
        занятым, и uvicorn переставал отвечать на /health при деградации сети.
        Берём лёгкий тикер и уводим вызов из петли в поток.
        """
        # (#okx-satellite-exchange-routing-2026-09-02) Клиент под БИРЖУ ЭТОГО
        # сигнала, не под текущую активную — см. класс-докстринг.
        market = MarketDataService(exchange=signal.exchange)
        snap = await asyncio.to_thread(market.ticker_snapshot, signal.symbol)
        await self._process_signal_core(
            db, bot, signal,
            price=float(snap["last"]),
            price_source=snap.get("source"),
            dirty_decision="dirty_price_skipped",
            alert_dirty=True,
        )

    async def _process_signal_core(
        self,
        db,
        bot: Bot,
        signal: Signal,
        *,
        price: float,
        price_source: str | None,
        dirty_decision: str,
        alert_dirty: bool,
    ):
        """(#audit-lifecycle-merge) ЕДИНЫЙ путь ведения сигнала.

        Раньше process_signal и process_signal_with_price были ~450 строками
        дублированного кода и УЖЕ разошлись: guard low_grade_capital_release
        существовал только в тестовом пути. Теперь оба пути зовут этот core.
        """
        # (#okx-satellite-exchange-routing-2026-09-02) Клиент под биржу ЭТОГО
        # сигнала — не под текущую активную. Один на весь core: все вызовы
        # ниже (before/after_tp1_decision, _fee_rate) — по этому же сигналу.
        exit_policy = ExitPolicyService(exchange=signal.exchange)

        price = float(price)

        entry_from = float(signal.entry_zone_json["from"])
        entry_to = float(signal.entry_zone_json["to"])
        stop = float(signal.stop_price)

        tp1 = float(signal.tp_json["tp1"])
        tp2 = float(signal.tp_json["tp2"])

        side = signal.side.lower()

        sane, guard_reason = self._is_price_sane_for_signal(signal, price)

        terminal_stop_hit = False
        terminal_tp2_hit = False

        if signal.status in ["opened", "tp1", "breakeven"]:
            terminal_stop_hit = self._hit_stop(side, price, stop)
            terminal_tp2_hit = self._hit_tp(side, price, tp2)

        terminal_level_hit = terminal_stop_hit or terminal_tp2_hit

        if not sane and not terminal_level_hit:
            payload = {
                "signal_id": signal.id,
                "symbol": signal.symbol,
                "side": signal.side,
                "price": price,
                "reason": guard_reason,
                "entry_zone": signal.entry_zone_json,
                "stop_price": signal.stop_price,
                "tp": signal.tp_json,
            }
            if price_source is not None:
                payload["source"] = price_source

            self.decisions.record(
                db,
                symbol=signal.symbol,
                status="warning",
                decision=dirty_decision,
                action=signal.side,
                payload=payload,
            )

            if alert_dirty:
                await self.router.owner_alert(
                    "DIRTY PRICE SKIPPED",
                    (
                        f"Signal #{signal.id}\n"
                        f"{signal.symbol} {signal.side}\n"
                        f"Price: {price}\n"
                        f"Reason: {guard_reason}\n"
                        f"Source: {price_source}"
                    )
                )

            db.flush()
            return

        safe_metric_price = price

        if not sane and terminal_stop_hit:
            safe_metric_price = self._stop_exit_price(stop, side)

        if not sane and terminal_tp2_hit:
            safe_metric_price = self._tp_exit_price(tp2)

        self._update_open_position_mark(db, signal, safe_metric_price)

        if signal.status in ["opened", "tp1", "breakeven"]:
            self._update_lifecycle_metrics(db, signal, safe_metric_price)

        if signal.status == "published":
            entry_ready, entry_fill_price = self.entry_trigger(signal, price, entry_from, entry_to)
            if entry_ready:
                execution = ExecutionEngine(db, exchange=signal.exchange)

                fresh = self.freshness.validate_signal(
                    symbol=signal.symbol,
                    side=side,
                    price=price,
                    entry_zone=signal.entry_zone_json,
                    stop_price=signal.stop_price,
                    tp=signal.tp_json,
                    expires_at=signal.expires_at,
                )

                if not fresh.allowed:
                    signal.status = "expired"
                    signal.closed_reason = fresh.reason

                    self.decisions.record(
                        db,
                        symbol=signal.symbol,
                        status="expired",
                        decision=f"signal_freshness_rejected_{fresh.reason}",
                        action=signal.side,
                        payload={
                            "signal_id": signal.id,
                            "freshness": fresh.payload,
                            "freshness_score": fresh.score,
                        },
                    )

                    db.flush()
                    return

                balance_usdt = self._equity_usdt(db, bot)
                if balance_usdt is None:
                    # (#no-paper-equity-in-live-2026-09-17) Баланс счёта не прочитан
                    # или пуст — сделка ждёт следующего прохода, а не открывается
                    # от бумажного капитала.
                    print(f"[LIVE] open #{signal.id} skipped: live balance unavailable")
                    return

                result = await execution.open_paper_position(
                    bot=bot,
                    signal=signal,
                    entry_price=entry_fill_price,
                    balance_usdt=balance_usdt,
                )

                plan = result.get("plan")

                if result.get("status") == "already_open":
                    signal.status = "rejected"
                    signal.closed_reason = "duplicate_position_already_open"

                    self.decisions.record(
                        db,
                        symbol=signal.symbol,
                        status="rejected",
                        decision=DECISION_POSITION_ALREADY_OPEN,
                        action=signal.side,
                        payload={
                            "signal_id": signal.id,
                            "symbol": signal.symbol,
                            "side": signal.side,
                            "entry_price": price,
                            "reason": "position_already_open_duplicate_signal_rejected",
                        },
                    )

                    await self.router.owner_alert(
                        "DUPLICATE SIGNAL REJECTED",
                        (
                            f"Signal #{signal.id}\n"
                            f"{signal.symbol} {signal.side}\n"
                            f"Причина: позиция по этой монете/стороне уже открыта."
                        ),
                    )

                    db.flush()
                    return

                if result.get("status") == "live_rejected":
                    # Биржа не приняла ордер — позиции нет ни там, ни здесь.
                    # Сигнал закрываем явно, робот уже остановлен kill-switch'ем
                    # в ExecutionEngine; молчаливый возврат оставил бы сигнал в
                    # published и цикл пытался бы открыть его снова и снова.
                    signal.status = "rejected"
                    signal.closed_reason = "live_order_rejected"

                    self.decisions.record(
                        db,
                        symbol=signal.symbol,
                        status="rejected",
                        decision="live_order_rejected",
                        action=signal.side,
                        payload={
                            "signal_id": signal.id,
                            "symbol": signal.symbol,
                            "side": signal.side,
                            "entry_price": price,
                            "reason": result.get("reason"),
                            "live": result.get("live"),
                        },
                    )

                    db.flush()
                    return

                if result.get("status") == "rejected":
                    signal.status = "rejected"

                    signal_plan = self._signal_plan_payload(signal)

                    if not signal_plan and plan:
                        signal_plan = {
                            "qty": getattr(plan, "qty", None),
                            "required_margin": getattr(plan, "required_margin", None),
                            "net_rr_tp1": getattr(plan, "net_rr_tp1", None),
                            "net_rr_tp2": getattr(plan, "net_rr_tp2", None),
                            "net_pnl_tp1": getattr(plan, "net_pnl_tp1", None),
                            "net_pnl_tp2": getattr(plan, "net_pnl_tp2", None),
                            "net_pnl_stop": getattr(plan, "net_pnl_stop", None),
                            "is_valid": getattr(plan, "is_valid", None),
                            "reject_reason": getattr(plan, "reject_reason", None),
                        }

                    extra = (
                        f"Сделка отклонена TradePlan.\n"
                        f"Причина: {result.get('reason')}"
                    )

                    if signal_plan:
                        extra += (
                            f"\nQty: {signal_plan.get('qty')}"
                            f"\nMargin: {signal_plan.get('required_margin')} USDT"
                            f"\nNet TP1: {signal_plan.get('net_pnl_tp1')} USDT"
                            f"\nNet TP2: {signal_plan.get('net_pnl_tp2')} USDT"
                            f"\nNet Stop: {signal_plan.get('net_pnl_stop')} USDT"
                            f"\nRR TP2: {signal_plan.get('net_rr_tp2')}"
                        )

                    await self.router.owner_alert(
                        "TRADE PLAN REJECTED",
                        f"Signal #{signal.id}\n{signal.symbol}\n{extra}",
                    )

                    self.decisions.record(
                        db,
                        symbol=signal.symbol,
                        status="rejected",
                        decision=DECISION_TRADE_PLAN_REJECTED,
                        action=signal.side,
                        payload={
                            "signal_id": signal.id,
                            "symbol": signal.symbol,
                            "side": signal.side,
                            "entry_price": price,
                            "reason": result.get("reason"),
                            "plan": signal_plan,
                        },
                    )

                    db.flush()
                    return

                signal.status = "opened"
                signal.opened_at = datetime.now(timezone.utc)

                synced_position = self._sync_open_position_with_signal_plan(
                    db=db,
                    signal=signal,
                    price=price,
                )

                lifecycle = self._update_lifecycle_metrics(db, signal, price)

                signal_plan = self._signal_plan_payload(signal)

                self.decisions.record(
                    db,
                    symbol=signal.symbol,
                    status="opened",
                    decision=DECISION_POSITION_OPENED,
                    action=signal.side,
                    payload={
                        "signal_id": signal.id,
                        "symbol": signal.symbol,
                        "side": signal.side,
                        "entry_price": price,
                        "entry_zone": signal.entry_zone_json,
                        "stop_price": signal.stop_price,
                        "tp": signal.tp_json,
                        "grade": signal.grade,
                        "confidence": signal.confidence,
                        "plan": signal_plan,
                        "lifecycle": lifecycle,
                        "position": {
                            "id": synced_position.id,
                            "qty": synced_position.qty,
                            "entry_price": synced_position.entry_price,
                            "mark_price": synced_position.mark_price,
                            "unrealized_pnl": synced_position.unrealized_pnl,
                        } if synced_position else None,
                    },
                )

                extra = f"Цена входа: {round(price, 4)}"

                if signal_plan:
                    extra += (
                        f"\nQty: {signal_plan.get('qty')}"
                        f"\nMargin: {signal_plan.get('required_margin')} USDT"
                        f"\nNet TP1: {signal_plan.get('net_pnl_tp1')} USDT"
                        f"\nNet TP2: {signal_plan.get('net_pnl_tp2')} USDT"
                        f"\nNet Stop: {signal_plan.get('net_pnl_stop')} USDT"
                        f"\nRR TP2: {signal_plan.get('net_rr_tp2')}"
                    )

                # Idempotency guard: avoid repeated "position activated" updates
                # when lifecycle processing is retried/concurrent.
                signal.plan_json = signal.plan_json or {}
                lifecycle_state = signal.plan_json.get("lifecycle") or {}
                entry_notified = bool(lifecycle_state.get("entry_notified"))

                if not entry_notified:
                    await self.router.publish_signal_update(
                        symbol=signal.symbol,
                        text_status=f"📥 Позиция активирована | Signal #{signal.id}",
                        extra=extra,
                        grade=signal.grade,
                    )
                    lifecycle_state["entry_notified"] = True
                    signal.plan_json["lifecycle"] = lifecycle_state
                    flag_modified(signal, "plan_json")

                db.flush()

        elif signal.status == "opened":
            entry_price_for_result = self._entry_for_result(db, signal, entry_from)

            if self._hit_stop(side, price, stop):
                exit_price = self._stop_exit_price(stop, side)

                await self._close_signal(
                    db,
                    signal,
                    exit_price=exit_price,
                    fallback_result_pct=self._result_pct(
                        side,
                        entry_price_for_result,
                        exit_price,
                    ),
                    reason="stop_loss",
                )
                return

            lifecycle = (signal.plan_json or {}).get("lifecycle") or {}
            entry_price = self._get_signal_entry_price(db, signal) or entry_from

            # Guard C-грейда: слабый сетап без MFE удерживает капитал — release.
            # (до merge существовал только в тестовом пути — дивергенция путей)
            current_pct_for_grade_guard = self._result_pct_precise(
                side,
                float(entry_price),
                float(safe_metric_price),
            )

            mfe_for_grade_guard = lifecycle.get("mfe_pct")

            if (
                str(signal.grade or "").upper() == "C"
                and mfe_for_grade_guard is not None
                and float(mfe_for_grade_guard) < 0.30
                and current_pct_for_grade_guard <= -0.05
            ):
                await self._close_signal(
                    db,
                    signal,
                    exit_price=float(safe_metric_price),
                    fallback_result_pct=current_pct_for_grade_guard,
                    reason="low_grade_capital_release",
                )
                return

            exit_decision = exit_policy.before_tp1_decision(
                side=side,
                entry_price=float(entry_price),
                current_price=float(safe_metric_price),
                stop_price=float(stop),
                tp1_price=float(tp1),
                mfe_pct=lifecycle.get("mfe_pct"),
                max_profit_price=lifecycle.get("max_profit_price"),
                symbol=signal.symbol,
                market_type=self._market_type(signal),
                # (#protective-net-gate-dead-2026-09-03) Без этого параметра
                # экономический гейт защитных выходов (MIN_PROTECTIVE_NET_USDT)
                # не работал вовсе — см. _position_notional_usdt.
                position_notional_usdt=self._position_notional_usdt(
                    db, signal, float(entry_price)
                ),
                signal_age_sec=self._signal_age_sec(lifecycle),
                trade_mode=(signal.plan_json or {}).get("trade_mode", "trend"),
                flow_against=_depth_flow_against(signal, side),
                # (#range-time-stop-2026-07-09) range-режим получает свой таймер.
                regime=(signal.plan_json or {}).get("regime"),
                # (#tz-trend-engine-2026-08-03) Приборы для выхода по ТЗ.
                # adx_peak — МАКСИМУМ за жизнь сделки: условие «разворот ADX из
                # зоны выше 50» по одному значению не проверяется, без памяти
                # оно вырождается в «ADX < 50» и закрывало бы каждую сделку,
                # которая до 50 не дошла.
                tz_context=self._tz_context(signal, lifecycle),
            )

            if exit_decision.exit:
                await self._close_signal(
                    db,
                    signal,
                    exit_price=exit_decision.exit_price,
                    fallback_result_pct=self._result_pct(
                        side,
                        float(entry_price),
                        exit_decision.exit_price,
                    ),
                    reason=exit_decision.reason,
                )
                return

            if self._hit_tp(side, price, tp1):
                signal.status = "tp1"

                # (#tp1-partial-2026-07-09) РЕАЛЬНАЯ частичная фиксация: закрываем
                # долю позиции по цене TP1. Раньше здесь двигался только стоп —
                # «частичная фиксация» была фикцией, и откат TP1→BE приносил ~0.
                partial_result = None
                if bool(getattr(settings, "TP1_PARTIAL_ENABLED", True)):
                    try:
                        partial_result = await ExecutionEngine(db, exchange=signal.exchange).partial_close_paper_position(
                            signal=signal,
                            exit_price=self._tp_exit_price(tp1),
                            share=float(getattr(settings, "TP1_PARTIAL_CLOSE_SHARE", 0.5)),
                            reason="tp1_partial",
                        )
                    except Exception as exc:  # noqa: BLE001 — фиксация не должна ронять ведение
                        partial_result = {"status": "error", "error": f"{type(exc).__name__}: {exc}"}
                    if partial_result and partial_result.get("status") == "partial_closed":
                        plan = dict(signal.plan_json or {})
                        plan["tp1_partial"] = {
                            "closed_qty": partial_result.get("closed_qty"),
                            "remaining_qty": partial_result.get("remaining_qty"),
                            "exit_price": self._tp_exit_price(tp1),
                            "net_pnl": partial_result.get("net_pnl"),
                            "total_cost": partial_result.get("total_cost"),
                            "at": datetime.now(timezone.utc).isoformat(),
                        }
                        signal.plan_json = plan
                        flag_modified(signal, "plan_json")

                # ── BREAKEVEN / ATR RATCHET STOP AFTER TP1 ──
                _be_position = self._get_open_position_for_signal(db, signal)
                _be_entry = float(_be_position.entry_price) if _be_position else float((entry_from + entry_to) / 2)
                
                # Извлекаем ставку рынка этой сделки
                _be_rate, _ = exit_policy._fee_rate(signal.symbol, self._market_type(signal))
                _be_fee = float(_be_rate) * 2 + float(getattr(settings, "SLIPPAGE_BUFFER_PCT", 0.0002))
                _be_new_stop = round(_be_entry * (1 + _be_fee), 8) if side == "long" else round(_be_entry * (1 - _be_fee), 8)

                # Проверяем, включен ли режим динамического дыхания ATR
                use_atr = bool(settings.TZ_USE_DYNAMIC_ATR_STOPS)
                _lifecycle_ctx = (signal.plan_json or {}).get("lifecycle") or {}
                _tz_ctx = self._tz_context(signal, _lifecycle_ctx) if use_atr else None
                _live_atr = float((_tz_ctx or {}).get("atr") or 0.0)

                if use_atr and _live_atr > 0:
                    # КРИТИЧЕСКИЙ ФИКС: Вместо удушения в безубыток, ставим стоп остатка на расстоянии ATR * 1.0 от TP1
                    # Это защищает сделку от превращения в лосс, но дает ей дышать на откатах после де-риска!
                    # (#one-key-one-meaning-2026-12-04) свой ключ, а не множитель failed_setup
                    _atr_buffer = _live_atr * float(settings.POST_TP1_ELASTIC_STOP_ATR_MULT)
                    if side == "long":
                        _elastic_stop = round(float(tp1) - _atr_buffer, 8)
                        # Стоп подтягивается только вверх, но не выше расчетного безубытка на первом этапе
                        _elastic_stop = max(_elastic_stop, _be_new_stop)
                        if _elastic_stop > float(signal.stop_price):
                            signal.stop_price = _elastic_stop
                    else:
                        _elastic_stop = round(float(tp1) + _atr_buffer, 8)
                        _elastic_stop = min(_elastic_stop, _be_new_stop)
                        if _elastic_stop < float(signal.stop_price):
                            signal.stop_price = _elastic_stop
                else:
                    # Legacy-откат, если ATR выключен или не рассчитан
                    if side == "long":
                        if _be_new_stop > float(signal.stop_price):
                            signal.stop_price = _be_new_stop
                    else:
                        if _be_new_stop < float(signal.stop_price):
                            signal.stop_price = _be_new_stop

                # Резервный замок post_tp1_lock (теперь безопасно регулируется фракталом 0.25 из Render)
                _lock_stop = self._post_tp1_lock_stop(
                    side, _be_entry, float(tp1), float(signal.stop_price),
                    float(getattr(settings, "POST_TP1_LOCK_FRAC", 0.0) or 0.0),
                )
                if _lock_stop is not None:
                    signal.stop_price = _lock_stop
                    _lock_plan = dict(signal.plan_json or {})
                    _lock_plan["post_tp1_lock"] = {
                        "frac": float(getattr(settings, "POST_TP1_LOCK_FRAC", 0.0)),
                        "stop": _lock_stop,
                        "breakeven_stop": _be_new_stop,
                    }
                    signal.plan_json = _lock_plan
                    flag_modified(signal, "plan_json")

                self.decisions.record(
                    db,
                    symbol=signal.symbol,
                    status="tp1",
                    decision=DECISION_TP1_REACHED,
                    action=signal.side,
                    payload={
                        "signal_id": signal.id,
                        "symbol": signal.symbol,
                        "side": signal.side,
                        "price": price,
                        "tp1": tp1,
                        "entry_zone": signal.entry_zone_json,
                        "stop_moved_to": (
                            "post_tp1_lock" if (signal.plan_json or {}).get("post_tp1_lock")
                            else "breakeven_after_tp1"
                        ),
                        "breakeven_stop": float(signal.stop_price),
                        "tp1_partial": (signal.plan_json or {}).get("tp1_partial"),
                        "lifecycle": signal.plan_json.get("lifecycle") if signal.plan_json else None,
                    },
                )

                _partial_note = ""
                _pp = (signal.plan_json or {}).get("tp1_partial")
                if _pp and _pp.get("net_pnl") is not None:
                    _partial_note = (
                        f" Зафиксировано {_pp.get('closed_qty')} @ {_pp.get('exit_price')} "
                        f"(net {_pp.get('net_pnl')} USDT)."
                    )
                await self.router.publish_signal_update(
                    symbol=signal.symbol,
                    text_status=f"✅ TP1 достигнут | Signal #{signal.id}",
                    extra=(
                        f"TP1 достигнут.{_partial_note} Стоп перенесён на breakeven "
                        f"{round(float(signal.stop_price), 6)}. Позиция защищена."
                    ),
                    grade=signal.grade,
                )

                db.flush()

        elif signal.status in ["tp1", "breakeven"]:
            position = self._get_open_position_for_signal(db, signal)
            entry_price = float(position.entry_price) if position else entry_from
            lifecycle = (signal.plan_json or {}).get("lifecycle") or {}

            tp2_partial = (signal.plan_json or {}).get("tp2_partial")

            # ХАРД-СТОП после TP1: breakeven/стоп закрывает позицию явно,
            # цена закрытия = уровень стопа (SOL #96).
            if self._hit_stop(side, price, stop):
                exit_price = self._stop_exit_price(stop, side)
                await self._close_signal(
                    db,
                    signal,
                    exit_price=exit_price,
                    fallback_result_pct=self._result_pct(side, entry_price, exit_price),
                    # (#progressive-tp2-2026-09-03) После частичной фиксации на
                    # TP2 стоп уже НЕ безубыток, а подтянутый трейл хвоста —
                    # причина закрытия обязана это отражать, иначе разбор увидит
                    # «сползли в ноль» там, где на деле забрали TP2 плюс часть
                    # хвоста.
                    reason=(
                        "tp2_trail_stop" if tp2_partial
                        else "post_tp1_lock_stop" if (signal.plan_json or {}).get("post_tp1_lock")
                        else "breakeven_stop"
                    ),
                )
                return

            if self._hit_tp(side, price, tp2) and not tp2_partial:
                # (#progressive-tp2-2026-09-03) TP2 — ЭТАП, а не потолок.
                # Раньше здесь стояло безусловное закрытие всей позиции по цене
                # ровно tp2: правый хвост срезался конструктивно, а статистика
                # «как часто TP2 достигается», которой гейтится вход, не могла
                # наблюдать превышение в принципе.
                if await self._start_tp2_trail(db, signal, side, tp2, entry_price):
                    db.flush()
                    return

                # Частичная фиксация не удалась (мелкая позиция / precision) —
                # прежнее поведение: закрываем целиком, ничего не теряем.
                exit_price = self._tp_exit_price(tp2)
                await self._close_signal(
                    db,
                    signal,
                    exit_price=exit_price,
                    fallback_result_pct=self._result_pct(side, entry_price, exit_price),
                    reason="tp2_reached",
                )
                return

            if tp2_partial:
                # Хвост после TP2: ведём трейлом, дальше по лестнице не идём —
                # её пороги построены вокруг «дошли до TP2 или откатились», а мы
                # уже ЗА TP2.
                await self._manage_tp2_trail(
                    db, signal, side, price, tp2, entry_price, exit_policy,
                )
                return

            exit_decision = exit_policy.after_tp1_decision(
                side=side,
                entry_price=entry_price,
                current_price=price,
                tp2_price=tp2,
                tp1_price=tp1,
                lifecycle=lifecycle,
                symbol=signal.symbol,
                market_type=self._market_type(signal),
                position_notional_usdt=self._position_notional_usdt(
                    db, signal, float(entry_price)
                ),
                signal_age_sec=self._signal_age_sec(lifecycle),
            )

            if exit_decision.exit:
                await self._close_signal(
                    db,
                    signal,
                    exit_price=exit_decision.exit_price,
                    fallback_result_pct=self._result_pct(
                        side,
                        entry_price,
                        exit_decision.exit_price,
                    ),
                    reason=exit_decision.reason,
                )
                return


    # Этапы, на которых часть позиции закрыта до финального выхода. Их
    # реализованный результат и издержки обязаны войти в итог сделки.
    _REALIZED_PARTS: tuple[str, ...] = ("tp1_partial", "tp2_partial")

    @classmethod
    def _realized_parts(cls, plan: dict) -> tuple[float | None, float | None]:
        """Сумма реализованного net и издержек всех частичных закрытий.

        None — частей не было: итог сделки тогда целиком из закрытия остатка.
        Издержки каждой части посчитаны на её собственный объём (комиссия входа
        и выхода на закрытую долю), так что сумма частей и остатка платит вход
        ровно один раз.
        """
        net = cost = None
        for key in cls._REALIZED_PARTS:
            part = (plan or {}).get(key) or {}
            try:
                if part.get("net_pnl") is not None:
                    net = (net or 0.0) + float(part["net_pnl"])
                if part.get("total_cost") is not None:
                    cost = (cost or 0.0) + float(part["total_cost"])
            except (TypeError, ValueError):
                continue
        return net, cost

    @staticmethod
    def _post_tp1_lock_stop(side: str, entry: float, tp1: float,
                            current_stop: float, frac: float) -> float | None:
        """Стоп остатка после TP1 на доле `frac` дистанции TP1 (0 — вход, 1 — TP1).

        (#post-tp1-lock-2026-09-11) None — уровень не нужен: доля выключена или
        уровень не лучше уже стоящего стопа (безубыток с буфером комиссии бывает
        выше малой доли). Только в сторону прибыли и не дальше самого TP1:
        стоп выше TP1 на лонге сработал бы на той же свече, что и TP1.
        """
        try:
            frac = min(max(float(frac), 0.0), 1.0)
            entry, tp1, current_stop = float(entry), float(tp1), float(current_stop)
        except (TypeError, ValueError):
            return None
        if frac <= 0 or entry <= 0 or tp1 <= 0:
            return None
        level = round(entry + (tp1 - entry) * frac, 8)
        if str(side).lower() == "long":
            return level if level > current_stop else None
        return level if level < current_stop else None

    # ── этап TP2: фиксация доли + трейл хвоста ──────────────────────────────
    # (#progressive-tp2-2026-09-03) Раньше достижение TP2 закрывало позицию
    # целиком по цене ровно tp2. Теперь TP2 — этап: фиксируем долю остатка и
    # ведём хвост трейлом, чей пол не опускается ниже TP2 минус буфер.

    def _tp2_trail_buffer_pct(self, tp1: float, tp2: float, entry_price: float) -> float:
        """Ширина трейла хвоста в процентах цены.

        Масштаб берём из отрезка TP1→TP2 САМОГО сигнала: уровни TP посчитаны
        динамически (r_mult из ADX/ATR/KAMA), значит длина отрезка и есть
        волатильность инструмента в цене. Доступна без сетевых вызовов и
        одинаково во всех режимах — в отличие от ATR, который в сопровождении
        добывает только трендовый _tz_context.
        """
        floor_pct = float(getattr(settings, "TP2_TRAIL_MIN_BUFFER_PCT", 0.20))
        try:
            leg_pct = abs(float(tp2) - float(tp1)) / float(entry_price) * 100.0
        except (TypeError, ValueError, ZeroDivisionError):
            return floor_pct
        if leg_pct <= 0:
            return floor_pct
        share = float(getattr(settings, "TP2_TRAIL_LEG_SHARE", 0.5))
        return max(floor_pct, leg_pct * share)

    def _ratchet_tp2_stop(self, signal: Signal, side: str, peak_price: float, buffer_pct: float) -> bool:
        """Подтягивает стоп за пиком. Только В СТОРОНУ ПРИБЫЛИ — храповик.

        Пик не может быть ниже TP2 (этап начинается по факту его достижения),
        поэтому отдельного «пола TP2» не нужно: он получается сам.
        """
        try:
            peak = float(peak_price)
            current = float(signal.stop_price)
        except (TypeError, ValueError):
            return False

        if peak <= 0:
            return False

        if str(side).lower() == "long":
            candidate = round(peak * (1 - float(buffer_pct) / 100.0), 8)
            if candidate > current:
                signal.stop_price = candidate
                return True
            return False

        candidate = round(peak * (1 + float(buffer_pct) / 100.0), 8)
        if candidate < current:
            signal.stop_price = candidate
            return True
        return False

    async def _start_tp2_trail(
        self, db, signal: Signal, side: str, tp2: float, entry_price: float,
    ) -> bool:
        """Фиксирует долю остатка на TP2 и переводит хвост в трейл.

        Возвращает False, если этап не состоялся (флаг выключен или позиция
        слишком мелкая для частичного закрытия) — вызывающий тогда закрывает
        сделку целиком, как раньше. Молчаливой потери прибыли тут быть не может.
        """
        if not bool(getattr(settings, "TP2_PROGRESSIVE_ENABLED", True)):
            return False

        exit_price = self._tp_exit_price(tp2)
        share = float(getattr(settings, "TP2_PARTIAL_CLOSE_SHARE", 0.5))

        try:
            partial = await ExecutionEngine(db, exchange=signal.exchange).partial_close_paper_position(
                signal=signal,
                exit_price=exit_price,
                share=share,
                reason="tp2_partial",
            )
        except Exception as exc:  # noqa: BLE001 — фиксация не должна ронять ведение
            partial = {"status": "error", "error": f"{type(exc).__name__}: {exc}"}

        if not partial or partial.get("status") != "partial_closed":
            return False

        tp1 = self._safe_float((signal.tp_json or {}).get("tp1"), 0.0)
        buffer_pct = self._tp2_trail_buffer_pct(tp1, tp2, entry_price)

        plan = dict(signal.plan_json or {})
        plan["tp2_partial"] = {
            "closed_qty": partial.get("closed_qty"),
            "remaining_qty": partial.get("remaining_qty"),
            # В live — реальный филл биржи (#live-close-safety-2026-09-16).
            "exit_price": float(partial.get("exit_price") or exit_price),
            "net_pnl": partial.get("net_pnl"),
            "total_cost": partial.get("total_cost"),
            # Пик хвоста стартует ровно с TP2: всё, что выше, — заработок этапа.
            "peak_price": float(exit_price),
            "buffer_pct": round(buffer_pct, 6),
            "at": datetime.now(timezone.utc).isoformat(),
        }
        signal.plan_json = plan
        flag_modified(signal, "plan_json")

        self._ratchet_tp2_stop(signal, side, float(exit_price), buffer_pct)

        self.decisions.record(
            db,
            symbol=signal.symbol,
            status=signal.status,
            decision=DECISION_TP2_REACHED,
            action=signal.side,
            payload={
                "signal_id": signal.id,
                "symbol": signal.symbol,
                "side": signal.side,
                "tp2": float(tp2),
                "stage": "tp2_partial_trail_armed",
                "tp2_partial": plan["tp2_partial"],
                "trail_stop": float(signal.stop_price),
            },
        )

        await self.router.publish_signal_update(
            symbol=signal.symbol,
            text_status=f"🎯 TP2 достигнут | Signal #{signal.id}",
            extra=(
                f"Зафиксировано {partial.get('closed_qty')} @ {exit_price} "
                f"(net {partial.get('net_pnl')} USDT). Остаток "
                f"{partial.get('remaining_qty')} ведём трейлом, стоп подтянут на "
                f"{round(float(signal.stop_price), 6)}."
            ),
            grade=signal.grade,
        )

        return True

    async def _manage_tp2_trail(
        self, db, signal: Signal, side: str, price: float,
        tp2: float, entry_price: float, exit_policy,
    ) -> None:
        """Ведение хвоста после TP2: храповик стопа + выход по затуханию."""
        plan = dict(signal.plan_json or {})
        tp2_partial = dict(plan.get("tp2_partial") or {})

        buffer_pct = self._safe_float(
            tp2_partial.get("buffer_pct"),
            float(getattr(settings, "TP2_TRAIL_MIN_BUFFER_PCT", 0.20)),
        )
        peak = self._safe_float(tp2_partial.get("peak_price"), float(tp2))

        new_peak = max(peak, float(price)) if side == "long" else min(peak, float(price))

        if new_peak != peak:
            tp2_partial["peak_price"] = round(float(new_peak), 8)
            plan["tp2_partial"] = tp2_partial
            signal.plan_json = plan
            flag_modified(signal, "plan_json")

        self._ratchet_tp2_stop(signal, side, new_peak, buffer_pct)

        decision = exit_policy.after_tp2_decision(
            side=side,
            entry_price=entry_price,
            current_price=price,
            tp2_price=tp2,
            peak_price=new_peak,
            symbol=signal.symbol,
            market_type=self._market_type(signal),
        )

        if decision.exit:
            await self._close_signal(
                db,
                signal,
                exit_price=decision.exit_price,
                fallback_result_pct=self._result_pct(side, entry_price, decision.exit_price),
                reason=decision.reason,
            )
            return

        db.flush()

    def _safe_float(self, value, default=None):
        try:
            if value is None:
                return default
            return float(value)
        except Exception:
            return default

    def _price_guard_bounds(self, signal: Signal):
        """
        Защита от грязных тиков / чужих цен / API-аномалий.

        Для long/short цена не должна улетать слишком далеко от торгового плана.
        Если улетела — lifecycle не закрывает сделку по этой цене, а пропускает тик.
        """
        entry_zone = signal.entry_zone_json or {}
        tp = signal.tp_json or {}

        entry_from = self._safe_float(entry_zone.get("from"))
        entry_to = self._safe_float(entry_zone.get("to"))
        stop = self._safe_float(signal.stop_price)
        tp1 = self._safe_float(tp.get("tp1"))
        tp2 = self._safe_float(tp.get("tp2"))

        values = [
            v for v in [entry_from, entry_to, stop, tp1, tp2]
            if v is not None and v > 0
        ]

        if not values:
            return None, None

        base_min = min(values)
        base_max = max(values)

        # Буфер 12% от диапазона плана, но минимум 3% от средней цены.
        mid = (base_min + base_max) / 2
        plan_range = max(base_max - base_min, mid * 0.03)
        buffer = max(plan_range * 1.2, mid * 0.03)

        min_allowed = max(0.00000001, base_min - buffer)
        max_allowed = base_max + buffer

        return min_allowed, max_allowed

    def _is_price_sane_for_signal(self, signal: Signal, price: float) -> tuple[bool, str | None]:
        if price is None or price <= 0:
            return False, "price_empty_or_non_positive"

        min_allowed, max_allowed = self._price_guard_bounds(signal)

        if min_allowed is None or max_allowed is None:
            return True, None

        if price < min_allowed:
            return False, f"price_below_guard: {price} < {min_allowed}"

        if price > max_allowed:
            return False, f"price_above_guard: {price} > {max_allowed}"

        return True, None

    def _price_in_entry_zone(self, price: float, entry_from: float, entry_to: float) -> bool:
        low = min(entry_from, entry_to)
        high = max(entry_from, entry_to)
        return low <= price <= high

    @staticmethod
    def limit_target_price(signal) -> float | None:
        from services.entry_zone import limit_target_price as _target

        return _target(getattr(signal, "plan_json", None))

    def entry_trigger(self, signal, price: float, entry_from: float,
                      entry_to: float) -> tuple[bool, float]:
        """Пора ли открывать и по какой цене.

        Рыночный вход срабатывает от касания коридора и книжится по текущей
        цене: именно так и ведёт себя рыночный ордер. Лимитный ждёт, пока цена
        дойдёт до самой цели, и книжится по ней — цена может пройти мимо
        ближней границы коридора и не дойти до цели, и тогда сделки нет. Разница
        в 0.06-0.10% на вход (#entry-drift-2026-09-19), и она же — причина, по
        которой часть сигналов лимитом не исполнится.
        """
        target = self.limit_target_price(signal)
        if target is None:
            return self._price_in_entry_zone(price, entry_from, entry_to), float(price)
        # (#limit-fill-honesty-2026-12-04) Касание цены заявки её не исполняет:
        # перед нашей заявкой стоит очередь. Филл засчитываем, только когда
        # рынок прошёл СКВОЗЬ уровень, — иначе бумага книжила maker-входы,
        # которых live не получил бы.
        through = bool(getattr(settings, "LIMIT_FILL_REQUIRE_TRADE_THROUGH", True))
        if str(signal.side or "").lower() == "long":
            reached = float(price) < target if through else float(price) <= target
        else:
            reached = float(price) > target if through else float(price) >= target
        return reached, target

    def _hit_tp(self, side: str, price: float, tp: float) -> bool:
        if side == "long":
            return price >= tp
        return price <= tp

    def _hit_stop(self, side: str, price: float, stop: float) -> bool:
        if side == "long":
            return price <= stop
        return price >= stop

    def _result_pct(self, side: str, entry: float, exit_price: float) -> float:
        if side == "long":
            return round(((exit_price - entry) / entry) * 100, 2)
        return round(((entry - exit_price) / entry) * 100, 2)

    def _stop_exit_price(self, stop: float, side: str | None = None) -> float:
        """
        В paper/backtest режиме стоп исполняется по уровню стопа,
        а не по последней цене, которая могла сильно перелететь стоп.

        (#paper-slippage-2026-07-09) Плюс адверс-слиппедж: стоп — маркет-ордер,
        на live филл ХУЖЕ уровня. long → ниже стопа, short → выше. Без side —
        прежнее поведение (точный уровень).
        """
        stop = float(stop)
        slip_pct = float(getattr(settings, "PAPER_STOP_ADVERSE_SLIPPAGE_PCT", 0.0)) / 100.0
        if slip_pct <= 0 or not side:
            return stop
        if str(side).lower() == "long":
            return stop * (1.0 - slip_pct)
        return stop * (1.0 + slip_pct)

    def _tp_exit_price(self, tp: float) -> float:
        """
        В paper/backtest режиме TP исполняется по целевому уровню.
        """
        return float(tp)

    def _entry_for_result(self, db, signal: Signal, fallback_entry: float) -> float:
        """
        Для расчёта результата используем реальную цену входа позиции,
        а не entry_from из зоны входа.
        """
        entry_price = self._get_signal_entry_price(db, signal)
        return float(entry_price) if entry_price is not None else float(fallback_entry)

    def _position_notional_usdt(
        self,
        db,
        signal: Signal,
        entry_price: float | None = None,
    ) -> float | None:
        """Номинал позиции в USDT — вход экономического гейта защитных выходов.

        (#protective-net-gate-dead-2026-09-03) ExitPolicyService считает
        `_estimated_net_usdt(...)` и НЕ фиксирует защитным выходом, если результат
        в USDT ниже MIN_PROTECTIVE_NET_USDT — это задокументировано тестом
        test_backstop_respects_net_usdt_floor. Но боевой вызов
        before_tp1_decision НИКОГДА не передавал position_notional_usdt: est_net
        всегда был None, ветка `est_net is None or est_net >= floor` всегда
        истинна, и гейт не отработал НИ РАЗУ ни в одной защитной ветке.

        Следствие в бою: защитные выходы фиксировали ОТРИЦАТЕЛЬНЫЙ нетто —
        ровно то, ради предотвращения чего гейт и написан (ADA #464: gross 0.0,
        net −0.33 = одна комиссия; ETH #474: net −0.02 за ~8 часов до хода,
        накрывшего оба TP).

        Источник размера — реальная открытая позиция (фактический филл), фолбэк —
        план сигнала. None означает «размер неизвестен» и сохраняет прежнее
        fail-open поведение гейта, а не блокирует выход вслепую.
        """
        position = self._get_open_position_for_signal(db, signal)

        qty = position.qty if position is not None else None
        price = position.entry_price if position is not None else None

        if qty is None:
            qty = signal.qty

        if price is None:
            price = (
                entry_price
                if entry_price is not None
                else self._get_signal_entry_price(db, signal)
            )

        try:
            qty_value = float(qty)
            price_value = float(price)
        except (TypeError, ValueError):
            return None

        if qty_value <= 0 or price_value <= 0:
            return None

        return qty_value * price_value

    def _result_pct_precise(self, side: str, entry: float, price: float) -> float:
        if not entry:
            return 0.0

        if side == "long":
            return round(((float(price) - float(entry)) / float(entry)) * 100, 4)

        return round(((float(entry) - float(price)) / float(entry)) * 100, 4)

    def _get_signal_entry_price(self, db, signal: Signal):
        position = self._get_latest_position_for_signal(db, signal)

        if position and position.entry_price is not None:
            return float(position.entry_price)

        entry_zone = signal.entry_zone_json or {}
        entry_from = entry_zone.get("from")
        entry_to = entry_zone.get("to")

        if entry_from is not None and entry_to is not None:
            return float((float(entry_from) + float(entry_to)) / 2)

        return None

    def _tz_context(self, signal: Signal, lifecycle: dict) -> dict | None:
        """Свежие показания приборов для выхода по ТЗ.

        (#tz-trend-engine-2026-08-03) Индикаторы считаются на КАЖДОМ проходе
        сопровождения, а не берутся с момента входа: выход по ТЗ — это ответ на
        вопрос «жив ли тренд СЕЙЧАС», и вчерашняя KAMA на него не отвечает.

        Пик ADX копится в lifecycle: `adx_peak` обновляется здесь же, потому что
        это единственное место, которое видит каждый тик сопровождения.
        """
        if not bool(getattr(settings, "TZ_TREND_EXIT_ONLY", False)):
            return None
        mode = str((signal.plan_json or {}).get("trade_mode") or "").lower()
        if mode not in ("trend", "trend_up", "trend_down", "ride"):
            return None
        try:
            from services.market_intelligence import MarketIntelligenceEngine

            engine = getattr(self, "_mi_engine", None)
            if engine is None:
                engine = MarketIntelligenceEngine()
                self._mi_engine = engine

            tf = str(getattr(settings, "TZ_TREND_TF", "1h"))
            snap = engine.market.multi_timeframe_snapshot(signal.symbol)
            df = (snap.get("timeframes") or {}).get(tf)
            if df is None:
                return None
            ctx = engine._analyze_timeframe(df, tf)
            if ctx is None:
                return None

            adx = float(getattr(ctx, "adx14", 0.0) or 0.0)
            prev_peak = float(lifecycle.get("adx_peak") or 0.0)
            peak = max(prev_peak, adx)
            lifecycle["adx_peak"] = round(peak, 4)

            return {
                "kama": float(getattr(ctx, "kama", 0.0) or 0.0) or None,
                "adx": adx or None,
                "adx_peak": peak or None,
                "obv": float(getattr(ctx, "obv", 0.0) or 0.0) or None,
                "obv_ema20": float(getattr(ctx, "obv_ema20", 0.0) or 0.0) or None,
                # (#atr-never-reached-the-exit-2026-08-26) БЕЗ ЭТОЙ СТРОКИ
                # адаптивный стоп не работал вовсе.
                #
                # `exit_policy` зовёт `tz_trend_exit.evaluate(atr=tz_context.get("atr"))`,
                # а этот словарь ключа "atr" не содержал — значит приходил None,
                # и условие `if use_atr and atr_v is not None` НИКОГДА не
                # выполнялось. Буфер под KAMA всегда брался из legacy-ветки:
                # фиксированные `TZ_EXIT_KAMA_BUFFER_PCT=0.5%` на любой
                # инструмент.
                #
                # При этом `TZ_USE_DYNAMIC_ATR_STOPS=true` и
                # `TZ_EXIT_KAMA_BUFFER_ATR_MULT=2.0` закреплены в блупринте и
                # показываются на странице конфига как действующие. Настройка
                # включена, значение подставлено, вход отсутствует — худший вид
                # мёртвого ключа: его не найти проверкой на фантомные имена.
                #
                # Во что обходилось: 0.5% — это 1.6 ATR для TRX (ATR 1h 0.32%)
                # и 0.45 ATR для XRP (1.12%). На одном буфер вдвое шире нужного,
                # на другом вдвое уже, и KAMA-выход срабатывал на обычном шуме:
                # XRP #423 закрыт `tz_kama` на −1.26%, AVAX #422 на −1.01%.
                "atr": float(getattr(ctx, "atr14", 0.0) or 0.0) or None,
            }
        except Exception:  # noqa: BLE001
            # Нет приборов — нет выхода по приборам. Возврат None роняет решение
            # обратно на прежнюю лестницу, а не оставляет позицию без присмотра.
            return None

    def _update_lifecycle_metrics(self, db, signal: Signal, price: float):
        """
        Сохраняет MFE/MAE по сигналу без новой миграции.

        MFE — maximum favorable excursion:
        максимальный плюс, который давал сигнал после открытия.

        MAE — maximum adverse excursion:
        максимальная просадка после открытия.
        """

        if signal.status not in ["opened", "tp1", "breakeven"]:
            return None

        entry_price = self._get_signal_entry_price(db, signal)

        if entry_price is None:
            return None

        side = signal.side.lower()
        current_pct = self._result_pct_precise(side, entry_price, price)

        plan = dict(signal.plan_json or {})
        lifecycle = dict(plan.get("lifecycle") or {})

        prev_mfe = lifecycle.get("mfe_pct")
        prev_mae = lifecycle.get("mae_pct")

        if prev_mfe is None or current_pct > float(prev_mfe):
            lifecycle["mfe_pct"] = current_pct
            lifecycle["max_profit_price"] = round(float(price), 6)

        if prev_mae is None or current_pct < float(prev_mae):
            lifecycle["mae_pct"] = current_pct
            lifecycle["max_drawdown_price"] = round(float(price), 6)

        # (#audit-traj) Компактная траектория для offline exit-replay: точки
        # [age_sec, pct] с даунсемплингом по шагу и адаптивным прореживанием.
        if bool(getattr(settings, "TRAJ_RECORD_ENABLED", True)):
            try:
                traj = list(lifecycle.get("traj") or [])
                step = float(lifecycle.get("traj_step") or getattr(settings, "TRAJ_MIN_STEP_PCT", 0.05))
                first_seen = lifecycle.get("first_seen_at")
                if first_seen:
                    _t0 = datetime.fromisoformat(str(first_seen).replace("Z", "+00:00"))
                    age = int(max((datetime.now(timezone.utc) - _t0).total_seconds(), 0))
                else:
                    age = 0
                last_pct = float(traj[-1][1]) if traj else None
                if last_pct is None or abs(current_pct - last_pct) >= step:
                    traj.append([age, round(current_pct, 4)])
                    max_pts = int(getattr(settings, "TRAJ_MAX_POINTS", 400))
                    if len(traj) > max_pts:
                        traj = traj[::2]
                        step = step * 2.0
                    lifecycle["traj"] = traj
                    lifecycle["traj_step"] = round(step, 4)
            except Exception:
                pass  # телеметрия не должна ломать ведение сделки

        lifecycle["entry_price"] = round(float(entry_price), 6)
        lifecycle["last_price"] = round(float(price), 6)
        lifecycle["current_pct"] = current_pct
        lifecycle["went_positive"] = bool(lifecycle.get("went_positive") or current_pct > 0)
        lifecycle["updates"] = int(lifecycle.get("updates") or 0) + 1
        lifecycle["last_seen_at"] = datetime.now(timezone.utc).isoformat()

        if not lifecycle.get("first_seen_at"):
            lifecycle["first_seen_at"] = datetime.now(timezone.utc).isoformat()

        plan["lifecycle"] = lifecycle
        signal.plan_json = plan
        flag_modified(signal, "plan_json")

        db.flush()

        return lifecycle

    def _finalize_lifecycle_metrics(
        self,
        db,
        signal: Signal,
        exit_price: float,
        result_pct: float,
        reason: str,
    ):
        plan = dict(signal.plan_json or {})
        lifecycle = dict(plan.get("lifecycle") or {})

        mfe_pct = lifecycle.get("mfe_pct")
        mae_pct = lifecycle.get("mae_pct")

        missed_profit_pct = None

        if mfe_pct is not None and result_pct is not None:
            missed_profit_pct = round(max(float(mfe_pct) - float(result_pct), 0.0), 4)

        lifecycle["closed_at"] = datetime.now(timezone.utc).isoformat()
        lifecycle["exit_price"] = round(float(exit_price), 6)
        lifecycle["final_result_pct"] = result_pct
        lifecycle["close_reason"] = reason
        lifecycle["missed_profit_pct"] = missed_profit_pct
        lifecycle["positive_then_negative"] = bool(
            lifecycle.get("went_positive")
            and result_pct is not None
            and float(result_pct) < 0
        )

        plan["lifecycle"] = lifecycle
        signal.plan_json = plan
        flag_modified(signal, "plan_json")

        db.flush()

        return lifecycle        

    async def _close_signal(self, db, signal: Signal, exit_price: float, fallback_result_pct: float, reason: str):
        if reason == "stop_loss" and signal.stop_price is not None:
            # (#paper-slippage-2026-07-09) Стоп закрывается по уровню С адверс-
            # слиппеджем (маркет-филл на live хуже уровня), а не по last price,
            # который мог перелететь стоп ещё дальше.
            exit_price = self._stop_exit_price(float(signal.stop_price), signal.side)

        execution = ExecutionEngine(db, exchange=signal.exchange)

        close_result = await execution.close_paper_position(
            signal=signal,
            exit_price=exit_price,
            reason=reason,
        )

        # (#live-close-safety-2026-09-16) Биржа не закрыла позицию — сделка
        # остаётся открытой: следующий проход сопровождения повторит закрытие.
        # Закрыть её здесь значило бы бросить позицию на бирже без присмотра.
        if close_result and close_result.get("status") == "live_close_failed":
            db.flush()
            return

        # В live цена закрытия — реальный филл биржи, а не расчётный уровень.
        if close_result and close_result.get("exit_price"):
            exit_price = float(close_result["exit_price"])

        if close_result:
            result_pct = close_result["net_pnl_pct"]
            net_pnl = close_result["net_pnl"]
            total_cost = close_result["total_cost"]
        else:
            result_pct = fallback_result_pct

            plan = signal.plan_json or {}

            if reason == "tp2_reached":
                net_pnl = signal.net_pnl_tp2 if signal.net_pnl_tp2 is not None else plan.get("net_pnl_tp2")
            elif reason == "stop_loss":
                net_pnl = signal.net_pnl_stop if signal.net_pnl_stop is not None else plan.get("net_pnl_stop")
            elif reason == "breakeven_stop":
                net_pnl = 0.0
            else:
                net_pnl = None

            total_cost = None

        # (#tp1-partial-2026-07-09) Итог сделки = закрытие остатка + реализованные
        # части. Без этого частичная фиксация терялась в отчётности.
        # (#tp2-partial-sum-2026-09-12) Складывалась только часть с TP1: этап
        # TP2 (#progressive-tp2-2026-09-03) писал свой net и издержки в план, и
        # в итог сделки они не попадали — лучшие сделки недосчитывались бы ровно
        # на зафиксированную на TP2 долю.
        partial_net, partial_cost = self._realized_parts(signal.plan_json or {})
        if partial_net is not None:
            net_pnl = round(float(net_pnl or 0.0) + partial_net, 6)
            if partial_cost is not None:
                total_cost = round(float(total_cost or 0.0) + partial_cost, 6)

        # (#result-units-2026-10-17) result_pct — % НОМИНАЛА (как mfe_pct, traj и
        # инвариант closed_net_pnl == notional*result_pct/100), НЕ % маржи: от маржи он
        # ×плечо и ломал phantom_fill / exit_replay / capture / ML. Считаем по итогу
        # сделки (net_pnl уже с частями) при любом исходе close_result.
        if net_pnl is not None:
            from services.result_units import pct_of_notional
            _pct = pct_of_notional(net_pnl, signal)
            if _pct is not None:
                result_pct = _pct

        signal.status = "closed"
        signal.result_pct = result_pct
        signal.closed_at = datetime.now(timezone.utc)

        signal.closed_exit_price = exit_price
        signal.closed_net_pnl = net_pnl
        signal.closed_total_cost = total_cost
        signal.closed_reason = reason

        lifecycle = self._finalize_lifecycle_metrics(
            db=db,
            signal=signal,
            exit_price=exit_price,
            result_pct=result_pct,
            reason=reason,
        )

        decision_map = {
            "stop_loss": DECISION_STOP_LOSS,
            "breakeven_stop": DECISION_BREAKEVEN_STOP,
            "tp2_reached": DECISION_TP2_REACHED,
            "protective_trailing_stop": "protective_trailing_stop",
            "adaptive_trailing_stop": "adaptive_trailing_stop",
            "trend_trailing_stop": "trend_trailing_stop",
            "adaptive_post_tp1_stop": "adaptive_post_tp1_stop",
            "failed_setup_exit": "failed_setup_exit",
            "low_grade_capital_release": "low_grade_capital_release",
        }

        decision = decision_map.get(reason, reason)

        self.decisions.record(
            db,
            symbol=signal.symbol,
            status="closed",
            decision=decision,
            action=signal.side,
            payload={
                "signal_id": signal.id,
                "symbol": signal.symbol,
                "side": signal.side,
                "exit_price": exit_price,
                "result_pct": result_pct,
                "net_pnl": net_pnl,
                "total_cost": total_cost,
                "reason": reason,
                "grade": signal.grade,
                "lifecycle": lifecycle,
            },
        )

        try:
            ml_log_result = MLTradeLogger().log_closed_signal(signal)
        except Exception as e:
            ml_log_result = {
                "status": "error",
                "error": f"{type(e).__name__}: {repr(e)}",
            }

        if ml_log_result.get("status") not in ["logged", "skipped"]:
            self.decisions.record(
                db,
                symbol=signal.symbol,
                status="warning",
                decision="ml_trade_log_failed",
                action=signal.side,
                payload={
                    "signal_id": signal.id,
                    "symbol": signal.symbol,
                    "side": signal.side,
                    "error": ml_log_result.get("error"),
                    "ml_log_result": ml_log_result,
                },
            )

        emoji = "✅" if result_pct >= 0 else "🛑"

        extra = f"Результат: {result_pct}%\nПричина: {reason}"

        if net_pnl is not None:
            extra += f"\nNet PnL: {net_pnl} USDT"
            # (#conv-pnl-rescale-2026-07-11) Разбивка: сколько дал TP1, сколько остаток —
            # иначе «TP1 дал 0.69, а закрылись на 0.61» выглядит противоречием.
            if partial_net is not None:
                _rest = round(float(net_pnl) - float(partial_net), 6)
                extra += f"\n· фиксация на TP1: {partial_net} USDT · остаток: {_rest} USDT"

        if total_cost is not None:
            extra += f"\nCosts: {total_cost} USDT"

        if lifecycle:
            extra += (
                f"\nMFE: {lifecycle.get('mfe_pct')}%"
                f"\nMAE: {lifecycle.get('mae_pct')}%"
                f"\nMissed profit: {lifecycle.get('missed_profit_pct')}%"
            )

            if lifecycle.get("positive_then_negative"):
                extra += "\n⚠️ Цена была в плюсе, но сделка закрылась в минус."

        await self.router.publish_signal_update(
            symbol=signal.symbol,
            text_status=f"{emoji} Позиция закрыта | Signal #{signal.id}",
            extra=extra,
            grade=signal.grade,
        )

        db.flush()

    async def process_signal_with_price(self, db, signal: Signal, price: float):
        """Тест/инъекция цены (owner endpoint): тот же core, без dirty-алертов."""
        bot = db.query(Bot).filter(Bot.id == signal.bot_id).first()

        if not bot:
            raise RuntimeError(f"Bot not found for signal_id={signal.id}")

        await self._process_signal_core(
            db, bot, signal,
            price=float(price),
            price_source=None,
            dirty_decision="dirty_test_price_skipped",
            alert_dirty=False,
        )


    async def expire_stale_signals(self, db, bot):
        now = datetime.now(timezone.utc)

        stale_signals = (
            db.query(Signal)
            .filter(
                Signal.bot_id == bot.id,
                Signal.status == "published",
                Signal.expires_at != None,
                Signal.expires_at < now
            )
            .all()
        )

        for signal in stale_signals:
            signal.status = "expired"
            signal.closed_reason = ("limit_not_filled" if self.limit_target_price(signal)
                                    else signal.closed_reason)

            self.decisions.record(
                db,
                symbol=signal.symbol,
                status="expired",
                decision=DECISION_SIGNAL_EXPIRED,
                action=signal.side,
                payload={
                    "signal_id": signal.id,
                    "symbol": signal.symbol,
                    "side": signal.side,
                    "entry_zone": signal.entry_zone_json,
                    "stop_price": signal.stop_price,
                    "tp": signal.tp_json,
                    "grade": signal.grade,
                    "expires_at": str(signal.expires_at),
                    # (#limit-entry-2026-09-19) У лимитного входа это не «зона не
                    # достигнута», а «ордер не исполнился». Без отдельной причины
                    # долю неисполнений лимитом не отличить от обычного протухания.
                    "reason": ("limit_not_filled" if self.limit_target_price(signal)
                               else "entry_zone_not_reached_before_expiry"),
                    "limit_target": self.limit_target_price(signal),
                },
            )

            await self.router.publish_signal_update(
                symbol=signal.symbol,
                text_status=f"⌛ Сигнал отменён | Signal #{signal.id}",
                extra="Цена не активировала зону входа в заданное время.",
                grade=signal.grade
            )

            db.flush()
