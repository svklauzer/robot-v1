import asyncio
import logging
from datetime import datetime, timezone, timedelta

from sqlalchemy.orm import Session
from core.config import settings

from services.confidence_scale import confidence_calibration
from services.loop_skip_reporter import (
    DECISION_SCAN_NO_CANDIDATE, DECISION_SCAN_RESUMED, LoopSkipReporter,
)
from services.entry_impulse_latch import ImpulseLatch, substitutes_adx_rising
from services.market_data import MarketDataService
from services.news_filter import NewsFilter
from services.strategy_engine import StrategyEngine
from services.ml_scorer import MLScorer
from services.ml_outcome_stats import MLOutcomeStatsService
from services.portfolio_engine import PortfolioEngine
from services.execution_engine import ExecutionEngine
from services.signal_broadcaster import SignalBroadcaster
from services.signal_lifecycle import SignalLifecycleManager
from services.signal_quality import SignalQualityService
from services.telegram_router import TelegramRouter
from services.trade_plan import TradePlanBuilder
from services.market_intelligence import MarketIntelligenceEngine
from services.exposure_guard import ExposureGuard
from services import trend_trigger, tz_entry_shadow, tp_reachability, momentum_gate, session_gate
from services.trend_resume import TrendResumeTracker
from services.regime_expectancy_sizer import RegimeExpectancySizer
from services.setup_reach import SetupReachService, apply_geometry as apply_setup_geometry
from services.symbol_performance_guard import SymbolPerformanceGuard
from services.production_entry_gate import ProductionEntryGate
from services.reentry_cooldown import ReEntryCooldownGuard
from services.anti_drain_guard import AntiDrainConfig, should_open_signal
from services.orderbook_analyzer import OrderBookAnalyzer
from services.orderbook_feed import ORDERBOOK_STORE, feed_exchange as ob_feed_exchange
from services.ml_trade_logger import MLTradeLogger
from services.ml_controller import MLController
from services.decision_event_service import DecisionEventService
from services.decision_config import snapshot as config_snapshot
from services.exit_policy import ExitPolicyService
from core.logging import log_event

from models.signal import Signal
from models.position import Position
from models.intelligence_event import IntelligenceEvent

logger = logging.getLogger(__name__)


def _snapshot_fee_rate(symbol: str, market_type: str | None,
                       exchange: str | None) -> float | None:
    """Ставка тейкера для снимка конфига сделки — по бирже, где она откроется.

    (#snapshot-fee-2026-09-11) С 02.09 (b12cd8a) у SignalLifecycleManager нет
    общего `exit_policy`: клиент биржи резолвится на каждый сигнал. Снимок
    продолжал звать `self.lifecycle.exit_policy._fee_rate`, AttributeError
    глотался молча — и у каждой сделки с 02.09 в снимке taker_fee=None,
    round_trip_pct=None, а net_safe_floor_pct записан по споту (0.60) даже для
    swap. Решения это не задевало — ведение считает ставку само, — но записи
    о сделках врали, и воспроизвести по ним гейт выхода было нельзя.
    Отказ теперь пишется в лог, а не исчезает.
    """
    try:
        rate, _ = ExitPolicyService(exchange=exchange)._fee_rate(symbol, market_type)
        return float(rate)
    except Exception as exc:  # noqa: BLE001 — снимок не должен ронять цикл
        log_event(logger, logging.WARNING, "config_snapshot_fee_unavailable",
                  symbol=symbol, market_type=market_type, exchange=exchange,
                  error_type=type(exc).__name__, error=str(exc))
        return None


class RobotLoop:
    def __init__(self):
        self.market = MarketDataService()
        self.news = NewsFilter()
        self.strategy = StrategyEngine()
        self.ml = MLScorer()
        self.portfolio = PortfolioEngine()

        self.intelligence = MarketIntelligenceEngine()
        self.trade_plan_builder = TradePlanBuilder()
        self.exposure_guard = ExposureGuard()
        self.symbol_performance_guard = SymbolPerformanceGuard()
        # (#regime-sizing-2026-07-30) Ось «класс входа»: symbol_performance_guard
        # судит символ, грейд и ML — отдельную сделку, а зарабатывает ли САМ
        # сетап, до этого не спрашивал никто.
        self.regime_sizer = RegimeExpectancySizer()
        # (#entry-impulse-2026-09-04) Защёлка импульса входа. В памяти цикла, а
        # не в БД: она утверждает «импульс был N минут назад», и восстановленная
        # после перезапуска запись означала бы разрешение входа по событию,
        # которого никто не видел.
        self.impulse_latch = ImpulseLatch()
        # (#trend-resume-2026-10-23) Наблюдатель «откат к EMA20 1h и возобновление».
        # Только тень: пишет снимок в plan, вход не меняет. История в памяти.
        self.trend_resume = TrendResumeTracker()
        # (#scan-visibility-2026-09-05) Вторая ось молчания ленты. Первая —
        # цикл не сделал шаг (её пишет skip_reporter). Эта — шаг сделан, но ни
        # один символ не дошёл до одобрения: тогда все выходы идут через
        # `continue` до первой записи, и лента гаснет полностью.
        self.scan_reporter = LoopSkipReporter(
            resumed_decision=DECISION_SCAN_RESUMED,
            # (#scan-flap-2026-09-05) Молчание объявляется сразу, а снимается
            # только после пяти минут непрерывной работы. Один проход с
            # одобренным символом — не возобновление: символ проходит отбор
            # сетапа и тут же блокируется своим гейтом, который пишет своё
            # событие. Без гистерезиса лента набирала пару «замолчал →
            # возобновил» каждые два тика.
            clear_hold_sec=float(getattr(settings, "SCAN_SILENCE_MIN_SEC", 300.0)),
        )
        # (#setup-reach-2026-07-30) Геометрия сделки из фактического разброса
        # сетапа: цель туда, куда он доходит, стоп туда, куда шум не достаёт.
        self.setup_reach = SetupReachService()
        self.production_gate = ProductionEntryGate()

        self.execution = ExecutionEngine()
        self.broadcast = SignalBroadcaster()
        self.lifecycle = SignalLifecycleManager()
        self.quality = SignalQualityService()
        self.telegram_router = TelegramRouter()
        self.ml_trade_logger = MLTradeLogger()
        self.ml_controller = MLController()
        self.ml_outcome_stats = MLOutcomeStatsService()
        self.decisions = DecisionEventService()

        # Grade stats cache: refreshed every 20 loop iterations (~20 min)
        # to pick up new closed trades without hitting disk every 60s.
        self._grade_stats_cache: dict | None = None
        self._grade_stats_loop_counter: int = 0
        self._GRADE_STATS_REFRESH_EVERY = 20

    async def step(
        self,
        db: Session,
        bot,
        headlines: list[str],
        balance_usdt: float,
        daily_loss_pct: float,
        drawdown_pct: float,
    ):
        """
        Основной цикл робота.

        Правильная ответственность этого слоя:
        1. Сопровождать уже опубликованные сигналы через lifecycle.
        2. Проверять news/risk.
        3. Генерировать новые качественные сигналы.
        4. Публиковать сигналы в FREE/VIP.
        5. Не открывать order напрямую здесь.

        Открытие paper-position происходит в SignalLifecycleManager,
        когда цена входит в entry zone.
        """

        news_state = self.news.classify(headlines)

        # Сначала сопровождаем уже существующие сигналы:
        # published → opened → tp1 → closed/expired
        await self.lifecycle.process_open_signals(db, bot)

        # Если новости плохие — новые входы не создаём,
        # но сопровождение выше уже произошло.
        if news_state["state"] == "block_new_entries":
            await self.broadcast.send_owner_alert(
                "TRADING BLOCKED",
                f"News block: {news_state['reasons']}"
            )
            return

        open_positions = (
            db.query(Position)
            .filter(
                Position.bot_id == bot.id,
                Position.status == "open"
            )
            .all()
        )

        # ── Динамический бюджет маржи на сделку (пред-проход) ─────────────────
        # Считаем готовых кандидатов цикла и делим свободную маржу. analyses_cache
        # переиспользуем в основном цикле, чтобы analyze_symbol не считался дважды.
        dyn_alloc = bool(getattr(settings, "ENABLE_DYNAMIC_MARGIN_ALLOC", True))
        dyn_budget = None
        analyses_cache: dict = {}
        _dyn_free = 0.0
        if dyn_alloc:
            try:
                # (#egress-guard-2026-07-26) Пред-проход ходит в биржу по всем
                # символам СИНХРОННО. В event loop это означало, что при
                # недоступной сети uvicorn не мог выполнить accept() — Render
                # писал «No open HTTP ports detected» и убивал инстанс, хотя
                # порт слушался. Уносим блокирующую работу в отдельный поток.
                dyn_budget, analyses_cache, _dyn_ready, _dyn_free = await asyncio.to_thread(
                    self._compute_dynamic_budget, db, bot, balance_usdt
                )
            except Exception as exc:  # noqa: BLE001
                print(f"[DYNAMIC MARGIN ERROR] {exc}")
                dyn_budget, analyses_cache, _dyn_free = None, {}, 0.0

        # Почему каждый символ не дошёл до одобрения. Собирается ради одной
        # записи в конце шага: семь часов тишины 04.09 читались как остановка
        # цикла, и на проверку живости задачи ушло полчаса.
        _scan_skips: dict[str, str] = {}
        _approved = 0

        for symbol in bot.config_json.get("symbols", []):
            # (#egress-guard-2026-07-26) analyze_symbol — синхронные сетевые вызовы
            # (OHLCV по 5 ТФ). Держать их в event loop нельзя: при сетевом сбое
            # они морозят весь веб-процесс.
            result = (
                analyses_cache[symbol]
                if symbol in analyses_cache
                else await asyncio.to_thread(self.intelligence.analyze_symbol, symbol)
            )
            if result is None:
                _scan_skips[symbol] = "no_analysis"
                continue

            # (#trend-resume-2026-10-23) Положение цены относительно EMA20 1h запоминается
            # на КАЖДОМ скане, в том числе при hold: иначе в истории будут дыры.
            self.trend_resume.observe(symbol, getattr(result, "timeframes", None))

            if result.action == "hold":
                _scan_skips[symbol] = f"hold:{getattr(result, 'reason', '') or 'no_reason'}"
                continue

            # (#entry-impulse-2026-09-04) Импульс замечается ДО всех отсевов.
            # Смысл защёлки в том, чтобы поймать событие, пока состояние ещё не
            # сложилось; наблюдать её после гейтов значило бы видеть ровно тот
            # поздний момент, который она и призвана обойти.
            for _side in ("long", "short"):
                self.impulse_latch.observe(symbol, _side, getattr(result, "timeframes", None))

            if result.setup_decision != "approve":
                _comment = ((result.setup_quality or {}).get("comment")
                            if isinstance(getattr(result, "setup_quality", None), dict) else None)
                _scan_skips[symbol] = f"{result.setup_decision}:{_comment or 'no_comment'}"
                continue

            _approved += 1

            # RANGE-скальп идёт по своему скорингу. Он обходит трендовые гейты
            # (grade-публикация, production_gate, symbol-policy), но проходит
            # генерик-защиту: plan/RR, symbol-performance, exposure, anti-drain.
            # range и crt идут одним «альт-стратегия» путём: байпас quality/production
            # гейтов + scalp-сайзинг (чтобы проходили anti-drain). Режим выхода
            # разводится отдельно через trade_mode (range→scalp, crt→trend-ride).
            # (#kill-losers-2026-07-28) Белый список торгуемых режимов.
            #
            # На 287 закрытых два режима дали −105.26 при общем результате
            # −101.64: trend_up_candidate (n=63, capture −26.4%) и
            # trend_down_candidate (n=91). То есть ВЕСЬ убыток системы сидел во
            # входах «по продолжению тренда». Прибыльны только разворот от
            # поддержки (+9.02, payoff 5.63) и CRT (+3.54); скальп около нуля,
            # но с лучшим capture в системе (37%).
            #
            # Отсекаем ДО прочих проверок: незачем гонять план и засорять ленту
            # решений кандидатами режимов, которые всё равно не торгуются.
            _regime = str(getattr(result, "regime", "") or "")
            _allowed_regimes = {
                r.strip() for r in str(getattr(settings, "TRADEABLE_REGIMES", "")).split(",")
                if r.strip()
            }
            if _allowed_regimes and _regime and _regime not in _allowed_regimes:
                continue

            # ── Трендовый вход: состояние → событие ──────────────────────────
            # (#trend-trigger-2026-07-30) `h4 trend_up AND h1 trend_up` держится
            # сутками, а зона входа = `last ±0.3%`. Пока состояние истинно,
            # движок покупает по цене очередного скана — вход оказывается
            # случайной выборкой из распределения цен внутри тренда. Замер:
            # −0.247R, ДИ [−0.429; −0.058], одинаково на обеих половинах.
            # Гейт запрещает догонять уже состоявшийся импульс.
            _trigger = trend_trigger.evaluate(
                getattr(result, "timeframes", None),
                regime=_regime,
                side=result.action,
            )
            if not _trigger.allowed:
                self.decisions.record(
                    db,
                    symbol=symbol,
                    status="blocked",
                    decision=_trigger.reason,
                    action=result.action,
                    regime=_regime,
                    radar_state=getattr(result, "radar_state", None),
                    confidence_hint=getattr(result, "confidence_hint", None),
                    payload=_trigger.as_dict(),
                )
                db.flush()
                continue

            # (#tz-enforce-2026-08-03, ревизия 08-04) Условия ТЗ. Считаются
            # всегда; блокируют вход при TZ_MODE=enforce для вооружённых семейств
            # (TZ_ENFORCE_CONDITIONS). Вооружены беспороговые kama,di,obv —
            # структурные фильтры входа (сторона KAMA, направление, объём). adx
            # (порог 23 «и растёт») и stoch (пересечение на баре) в тени: замер
            # дал ADX 16–19 на сетапах, enforce на 23 останавливал трендовый
            # контур целиком. Копим их распределение в тени, калибруем по данным.
            _tz = tz_entry_shadow.evaluate(
                getattr(result, "timeframes", None),
                regime=_regime,
                side=result.action,
            )
            _tz_block, _tz_reason = tz_entry_shadow.should_block(
                _tz, sample_size=tz_entry_shadow.observed_sample_size()
            )

            # (#entry-impulse-2026-09-04) Живая защёлка снимает ОДИН отказ —
            # `adx_not_rising`, и только его прочтение «ADX обязан расти именно
            # сейчас». Направление, сторона KAMA и объём остаются как были: она
            # утверждает «импульс был недавно», а не «всё прочее в порядке».
            _latch = self.impulse_latch.snapshot(symbol, result.action)
            if (
                _tz_block
                and substitutes_adx_rising(_latch)
                and tz_entry_shadow.blocking_families(_tz) == ["adx_rising"]
            ):
                _tz_block = False
                _tz_reason = "adx_rising_latched"
            if _tz_block:
                # Дедуп как у прочих блоков: трендовый кандидат живёт весь up/down-
                # leg (состояние, не событие), и без дедупа один и тот же tz-блок
                # писался КАЖДЫЙ скан (~67с) — ADA/TRX «висли» десятками строк за
                # минуты и раздували intelligence_events.
                if self._should_record_block_event(db, symbol, "tz_entry_conditions"):
                    self.decisions.record(
                        db,
                        symbol=symbol,
                        status="blocked",
                        decision="tz_entry_conditions",
                        action=result.action,
                        regime=_regime,
                        radar_state=getattr(result, "radar_state", None),
                        confidence_hint=getattr(result, "confidence_hint", None),
                        payload={**_tz.as_dict(), "enforce_reason": _tz_reason,
                                 "impulse_latch": _latch},
                    )
                    db.flush()

                # (#cascade-second-pass-2026-08-22) Второй проход каскада.
                #
                # Каскад (trend → CRT → range → scalp) отрабатывает ВНУТРИ
                # analyze_symbol, а этот гейт — здесь, то есть позже. Трендовый
                # approve останавливал каскад, потом вход блокировался по KAMA, и
                # альтернативные движки по символу не пробовались вообще.
                # Замер 22.08: аптренд переваливал (ADX 37→22, DI в минусе, цена
                # под KAMA) — тренду входить нельзя и правильно, но именно такой
                # переходный рынок и есть территория range/scalp.
                #
                # Просим разбор БЕЗ трендового пути. Снимок ТФ переиспользуется
                # из кэша, второй выкачки OHLCV не будет.
                _alt = None
                try:
                    _alt = await asyncio.to_thread(
                        self.intelligence.analyze_symbol, symbol, skip_trend=True
                    )
                except Exception as exc:  # noqa: BLE001 — фолбэк не критичен
                    print(f"[CASCADE FALLBACK ERROR] {symbol}: {exc}")

                if (
                    _alt is None
                    or _alt.action == "hold"
                    or _alt.setup_decision != "approve"
                    or str(getattr(_alt, "regime", "")) == _regime
                ):
                    continue

                # Альтернатива нашлась — дальше символ идёт по ней, через ВСЕ
                # обычные гейты (quality, production, depth, anti-drain).
                result = _alt
                _regime = str(getattr(result, "regime", "") or "")

            is_range = str(getattr(result, "regime", "")) in ("range", "crt", "scalp")

            # Range-шорт включается своим флагом RANGE_ALLOW_SHORT и не зависит
            # от трендового ALLOW_SHORTS — поэтому range его не блокирует.
            if result.action == "short" and not settings.ALLOW_SHORTS and not is_range:
                if self._should_send_short_block_alert(db, symbol):
                    await self.broadcast.send_owner_alert(
                        "SHORT CANDIDATE OBSERVED",
                        (
                            f"{symbol}\n"
                            f"Short-кандидат найден, но текущий режим исполнения "
                            f"{settings.execution_market_type} / shorts_disabled.\n"
                            f"Short-сигнал не публикуется до подключения margin/futures short execution module.\n"
                            f"Regime: {result.regime}\n"
                            f"Confidence: {result.confidence_hint}\n"
                            f"Scores: {result.scores}"
                        )
                    )

                    event = IntelligenceEvent(
                        symbol=symbol,
                        status="blocked",
                        decision="short_candidate_but_shorts_disabled",
                        action=result.action,
                        regime=result.regime,
                        radar_state=result.radar_state,
                        confidence_hint=result.confidence_hint,
                        setup_score=result.setup_quality.get("final_score", 0.0) if result.setup_quality else 0.0,
                        payload_json={
                            "symbol": symbol,
                            "status": "blocked",
                            "decision": "short_candidate_but_shorts_disabled",
                            "alert_decision": "robot_short_candidate_alert_sent",
                            "block_reason": f"current_execution_mode_{settings.execution_market_type}_shorts_disabled",
                            "action": result.action,
                            "regime": result.regime,
                            "radar_state": result.radar_state,
                            "confidence_hint": result.confidence_hint,
                            "scores": result.scores,
                            "setup_quality": result.setup_quality,
                            "setup_decision": result.setup_decision,
                            "reason": result.reason,
                        },
                    )

                    db.add(event)
                    db.flush()

                continue

            entry_from = float(result.entry_zone[0])
            entry_to = float(result.entry_zone[1])

            # (#entry-zone-2026-07-27) Зона входа с учётом книги. Раньше она
            # строилась только от последней цены: depth-гейт решал «входить или
            # нет», но КУДА ставить цену — не влиял, и вход шёл фактически по
            # рынку при любом состоянии стакана.
            # Считаем зону в try (сбой расчёта не должен ронять цикл), но решение
            # по её вердикту принимаем СНАРУЖИ. Пока `continue` стоял внутри try,
            # любое исключение в теле ветки отмены — включая отсутствующий
            # атрибут — гасилось except'ом, вето не срабатывало, и кандидат,
            # который зона отвергла, всё равно уходил в публикацию.
            _ez = None
            try:
                from services.entry_zone import evaluate as _entry_zone_eval

                _ez = _entry_zone_eval(
                    side=result.action,
                    last_price=(entry_from + entry_to) / 2.0,
                    snapshot=ORDERBOOK_STORE.snapshot(symbol),
                    regime=str(result.regime or ""),
                )
            except Exception as exc:  # noqa: BLE001
                _ez = None
                print(f"[ENTRY ZONE ERROR] {symbol}: {exc}")

            if _ez is not None and not _ez.allowed:
                self.decisions.record(
                    db, symbol=symbol, status="rejected",
                    decision="entry_zone_support_too_far", action=result.action,
                    payload=_ez.to_payload(),
                )
                db.flush()
                continue

            if _ez is not None and _ez.entry_from is not None and _ez.entry_to is not None:
                entry_from, entry_to = float(_ez.entry_from), float(_ez.entry_to)

            # ФИКС (#4): round(...,2) ломал суб-долларовые символы. Для ADA
            # (~0.166) середина зоны 0.1662 округлялась до 0.17 — это ВЫШЕ стопа
            # шорта (0.1686), поэтому проверка tp2<tp1<entry<stop падала и КАЖДЫЙ
            # цикл выдавал invalid_short_directional_levels, отсекая лучшие сетапы.
            # Используем точность цены биржи вместо жёсткого round(.,2).
            entry_mid = (entry_from + entry_to) / 2.0
            try:
                entry_price = float(
                    self.trade_plan_builder.htx.price_to_precision(symbol, entry_mid)
                )
            except Exception:
                entry_price = entry_mid

            stop = float(result.stop_price)
            tp1 = float(result.tp["tp1"])
            tp2 = float(result.tp["tp2"])

            # ── Геометрия из фактического разброса сетапа ────────────────────
            # (#setup-reach-2026-07-30) ВЫКЛЮЧЕНО ПО УМОЛЧАНИЮ: гипотеза
            # проверена и отвергнута. Цель, обрезанная по p60 MFE, забирает
            # мелкую прибыль чаще, но убивает хвосты (tp2 +3.55 на сделку,
            # ride-trail +2.99), на которых держится вся система: −14.28 →
            # −19.53 USDT на 82 сделках, хуже базы на всех 15 комбинациях
            # квантилей. Вызов оставлен для повторной проверки на большей
            # выборке и ради поля `setup_reach` в плане. Разбор, включая
            # ошибку первого измерения, — в services/setup_reach.py.
            _reach = self.setup_reach.profile(
                db, getattr(result, "regime", None), bot_id=bot.id
            )
            stop, tp1, tp2, _reach_report = apply_setup_geometry(
                side=result.action,
                entry_price=entry_price,
                stop_price=stop,
                tp1=tp1,
                tp2=tp2,
                profile=_reach,
            )
            if _reach_report.get("applied"):
                stop = float(self._round_price(symbol, stop))
                tp1 = float(self._round_price(symbol, tp1))
                tp2 = float(self._round_price(symbol, tp2))

            # (#stop-cap-2026-12-05) стоп не шире TP1 — включается флагом после
            # проверки на ходе цены (/analytics/stop-width-market)
            from services import target_geometry as _tg_cap

            # Цепочка cap → снап к тику (к входу) → пол — одна функция для основного
            # пути и пред-прохода (#stop-chain-2026-12-10).
            _chain = _tg_cap.finalize_stop(
                side=result.action, entry=entry_price, stop=stop, tp1=tp1,
                regime=str(result.regime or ""),
                round_fn=lambda _p: self._round_price(symbol, _p),
            )
            _stop_cap = _chain["stop_cap"]
            _stop_floor = _chain["stop_floor"]
            stop = float(_chain["stop"])

            # (#market-path-2026-12-04) TP2 — не дальше уровня, который рынок
            # даёт: выбирается по ходу цены после похожих входов (свечи до
            # касания стопа). Только подтягивает цель стратегии, не отодвигает.
            _cost_pct = tp_reachability.round_trip_cost_pct(symbol)
            _tp2_cap = {}
            try:
                _tp2_cap = tp_reachability.cap_tp2(
                    db, regime=str(result.regime or ""), side=result.action,
                    entry=entry_price, stop=stop, tp1=tp1, tp2=tp2, cost_pct=_cost_pct,
                )
                if _tp2_cap.get("applied"):
                    tp2 = float(self._round_price(symbol, float(_tp2_cap["tp2"])))
            except Exception as exc:  # noqa: BLE001 — нет траекторий/БД: цель стратегии
                _tp2_cap = {"error": str(exc)[:200]}

            # (#target-geometry-2026-12-04) Первая структурная цель обязана
            # оплачивать риск: сделки с целью ближе стопа теряют −0.24..−0.71R
            # в обеих половинах замера. См. services/target_geometry.py.
            try:
                from services import target_geometry as _tg

                _geo = _tg.evaluate(side=result.action, entry=entry_price, stop=stop,
                                    tp1=tp1, tp2=tp2, regime=str(result.regime or ""))
            except Exception as exc:  # noqa: BLE001 — гейт не должен ронять цикл
                _geo = None
                print(f"[TARGET GEOMETRY ERROR] {symbol}: {exc}")
            if _geo is not None and _geo.get("would_block"):
                self.decisions.record(
                    db, symbol=symbol,
                    status="rejected" if _geo["blocks"] else "shadow",
                    decision="target_below_stop" if _geo["blocks"] else "target_below_stop_shadow",
                    action=result.action,
                    payload={"regime": result.regime, "entry": entry_price, "stop": stop,
                             "tp1": tp1, "tp2": tp2, "geometry": _geo,
                             "stop_cap": _stop_cap, "stop_floor": _stop_floor,
                             "target_r_raw": _tg.raw_target_r(
                                 side=result.action, entry=entry_price, stop=stop,
                                 tp1=tp1, tp2=tp2, regime=str(result.regime or ""))},
                )
                if _geo["blocks"]:
                    db.flush()
                    continue

            signal_payload = {
                "action": result.action,
                "symbol": symbol,
                "entry_zone": [entry_from, entry_to],
                "stop_price": stop,
                "tp": {
                    "tp1": tp1,
                    "tp2": tp2,
                },
                "reason": f"intelligence_{result.reason}",
            }

            _conf_details: dict = {}
            effective_confidence = self._intelligence_effective_confidence(result, _conf_details)

            setup_quality = result.setup_quality if isinstance(result.setup_quality, dict) else {}
            setup_score = setup_quality.get("final_score")
            setup_decision = result.setup_decision

            grade = self.quality.grade(
                confidence=result.confidence_hint,
                rationale=signal_payload["reason"],
                regime=result.regime,
                setup_score=setup_score,
                effective_confidence=effective_confidence,
            )

            expires_at = self.quality.expiry_time(grade)

            should_publish = is_range or self.quality.should_publish_to_clients(
                grade=grade,
                setup_score=setup_score,
                effective_confidence=effective_confidence,
                setup_decision=setup_decision,
                setup_quality=setup_quality,
            )

            if not should_publish:
                await self.broadcast.send_owner_alert(
                    "INTELLIGENCE LOW QUALITY",
                    (
                        f"{symbol} {result.action}\n"
                        f"Grade: {grade}\n"
                        f"Confidence: {result.confidence_hint}\n"
                        f"Effective confidence: {effective_confidence}\n"
                        f"Setup score: {setup_score}\n"
                        f"Setup decision: {setup_decision}\n"
                        f"Regime: {result.regime}\n"
                        f"Reason: {result.reason}\n"
                        f"Scores: {result.scores}"
                    )
                )
                continue

            # ── Post-loss cooldown (только range-скальп) ────────────────────
            # После убыточного закрытия по символу+стороне не лезем повторно
            # N минут — режет churn. CRT/тренд не трогаем.
            if (
                str(getattr(result, "regime", "")) == "range"
                and bool(getattr(settings, "POST_LOSS_COOLDOWN_ENABLED", True))
            ):
                cd_min = float(getattr(settings, "POST_LOSS_COOLDOWN_MIN", 25.0))
                last_loss = (
                    db.query(Signal)
                    .filter(
                        Signal.symbol == symbol,
                        Signal.side == result.action,
                        Signal.status == "closed",
                        Signal.closed_net_pnl < 0,
                    )
                    .order_by(Signal.closed_at.desc())
                    .first()
                )
                if last_loss is not None and last_loss.closed_at is not None:
                    closed_at = last_loss.closed_at
                    if closed_at.tzinfo is None:
                        closed_at = closed_at.replace(tzinfo=timezone.utc)
                    age_min = (datetime.now(timezone.utc) - closed_at).total_seconds() / 60.0
                    if age_min < cd_min:
                        if not self._should_record_block_event(db, symbol, "blocked_post_loss_cooldown"):
                            continue
                        db.add(
                            IntelligenceEvent(
                                symbol=symbol,
                                status="blocked",
                                decision="blocked_post_loss_cooldown",
                                action=result.action,
                                regime=result.regime,
                                radar_state=result.radar_state,
                                confidence_hint=result.confidence_hint,
                                setup_score=result.setup_quality.get("final_score", 0.0) if result.setup_quality else 0.0,
                                payload_json={
                                    "symbol": symbol,
                                    "status": "blocked",
                                    "decision": "blocked_post_loss_cooldown",
                                    "side": result.action,
                                    "cooldown_min": cd_min,
                                    "since_loss_min": round(age_min, 1),
                                    "last_loss_signal_id": last_loss.id,
                                    "last_loss_reason": last_loss.closed_reason,
                                },
                            )
                        )
                        db.flush()
                        continue

            # ── Depth-гейт (стакан): спред + OBI/стенки подтверждают вход ──────
            # Нет свежих WS-данных → pass-through (не блокируем торговлю).
            if bool(getattr(settings, "ENABLE_ORDERBOOK_ENGINE", False)) and bool(getattr(settings, "OB_GATE_ENTRIES", True)):
                ob_snap = ORDERBOOK_STORE.snapshot(symbol)
                if ob_snap and ob_snap.get("age_sec", 1e9) > float(getattr(settings, "OB_DATA_MAX_AGE_SEC", 15.0)):
                    ob_snap = None
                ob_sig = OrderBookAnalyzer.analyze(ob_snap, levels=int(getattr(settings, "OB_DEPTH_LEVELS", 10)))
                # LiquidityGuard: кормим адаптивную базу спредом символа и блокируем
                # вход при аномально широком спреде (свип-риск тонкой ликвидности).
                try:
                    from services.liquidity_guard import LIQUIDITY_GUARD
                    _sp_bps = (ob_sig.spread_pct * 100.0) if ob_sig and ob_sig.spread_pct is not None else None
                    _liq_block, _liq_reason, _ = LIQUIDITY_GUARD.entry_blocked(symbol, sp_bps=_sp_bps)
                except Exception:
                    _liq_block, _liq_reason = False, ""
                # Профиль-зависимый спред-кап: scalp/range — туго (фил критичен),
                # trend/crt (POSITION) — шире (едем 1.5–3%, спред 0.1–0.2% = шум).
                _is_position = str(result.regime or "").lower() not in ("range", "scalp")
                _max_spread = float(getattr(
                    settings,
                    "OB_POSITION_MAX_SPREAD_PCT" if _is_position else "OB_MAX_SPREAD_PCT",
                    0.20 if _is_position else 0.08,
                ))
                # (#depth-profiles-2026-07-27) Пороги реакции на стакан — из
                # профиля движка. Скальп на 1m и тренд с 4h-биасом не должны
                # реагировать одинаково: информативность мгновенного потока
                # падает с горизонтом сделки. Раньше по профилю разделялся
                # только спред, из-за чего трендовые сетапы со score 88–100
                # резались секундным перекосом стакана.
                from services.depth_profiles import depth_gate_params

                _dp = depth_gate_params(result.regime)
                _dp["max_spread_pct"] = _max_spread   # спред уже выбран выше
                ob_ok, ob_reason = OrderBookAnalyzer.entry_gate(
                    result.action, ob_sig,
                    **{k: v for k, v in _dp.items() if k != "profile"},
                )
                if not ob_ok or _liq_block:
                    _block_reason = ob_reason if not ob_ok else f"liq_spread:{_liq_reason}"
                    if not self._should_record_block_event(db, symbol, "blocked_depth_gate"):
                        continue
                    db.add(
                        IntelligenceEvent(
                            symbol=symbol,
                            status="blocked",
                            decision="blocked_depth_gate",
                            action=result.action,
                            regime=result.regime,
                            radar_state=result.radar_state,
                            confidence_hint=result.confidence_hint,
                            setup_score=result.setup_quality.get("final_score", 0.0) if result.setup_quality else 0.0,
                            payload_json={"symbol": symbol, "status": "blocked", "decision": "blocked_depth_gate", "reason": _block_reason, "depth": ob_sig.as_dict()},
                        )
                    )
                    db.flush()
                    continue

            # Динамический бюджет применяем к ТРЕНДОВЫМ позициям (не range/scalp/crt —
            # у них свой малый scalp-сайзинг). Кандидат один → весь free; несколько →
            # поровну. None → старый %-сайзинг.
            _pos_margin_cap = dyn_budget if (dyn_alloc and dyn_budget and not is_range) else None
            # (#grade-ml-2026-07-06) Кэп «одинокого кандидата» больше НЕ по грейду
            # (грейд по факту всегда B — пороги A/A+ недостижимы). Базовый план строим
            # на полный бюджет (dyn_budget), а conviction-сайзинг по ml_score применяем
            # ПОСЛЕ ML-оценки (там ml_score уже известен). ML off → откат на grade.
            # См. блок «Conviction sizing» ниже.
            plan = self.trade_plan_builder.build_plan(
                symbol=symbol,
                side=result.action,
                entry_price=entry_price,
                stop_price=stop,
                tp1=tp1,
                tp2=tp2,
                balance_usdt=balance_usdt,
                scalp=is_range,
                position_margin_usdt_cap=_pos_margin_cap,
            )

            if not plan.is_valid:
                # (а) Тихий скип: при динамическом сплите низкая свободная маржа даёт
                # qty ниже биржевого минимума — это «нет места», а не брак сетапа.
                # Не засоряем ленту rejected-событиями и алертами.
                if str(plan.reject_reason or "") == "qty_below_exchange_min_amount":
                    continue
                if self._should_send_plan_reject_alert(db, symbol, str(plan.reject_reason or "unknown")):
                    await self.broadcast.send_owner_alert(
                        "INTELLIGENCE TRADE PLAN REJECTED",
                        (
                            f"{symbol} {result.action}\n"
                            f"Reason: {plan.reject_reason}\n"
                            f"Regime: {result.regime}\n"
                            f"Confidence: {result.confidence_hint}\n"
                            f"Entry: {entry_price}\n"
                            f"Stop: {stop}\n"
                            f"TP1: {tp1}\n"
                            f"TP2: {tp2}\n"
                            f"Net TP1: {plan.net_pnl_tp1} USDT\n"
                            f"Net TP2: {plan.net_pnl_tp2} USDT\n"
                            f"Net Stop: {plan.net_pnl_stop} USDT\n"
                            f"RR TP2: {plan.net_rr_tp2}\n"
                            f"Scores: {result.scores}"
                        )
                    )

                # (#reject-event-dedup-2026-07-21) Один и тот же кандидат может
                # реджектиться КАЖДЫЙ цикл часами (TRX trend_up:
                # tp2_net_pnl_below_min_usdt каждые 1-2 мин при занятом бюджете) —
                # лента событий забивается дублями. Пишем событие не чаще, чем раз
                # в REJECT_EVENT_THROTTLE_MINUTES для той же пары symbol+reason;
                # сам гейт экономики НЕ меняется, дедуп только телеметрии.
                if self._should_record_reject_event(db, symbol, str(plan.reject_reason or "trade_plan_invalid")):
                    db.add(
                        IntelligenceEvent(
                            symbol=symbol,
                            status="rejected",
                            decision=str(plan.reject_reason or "trade_plan_invalid"),
                            action=result.action,
                            regime=result.regime,
                            radar_state=result.radar_state,
                            confidence_hint=result.confidence_hint,
                            setup_score=result.setup_quality.get("final_score", 0.0) if result.setup_quality else 0.0,
                            payload_json={
                                "symbol": symbol,
                                "status": "rejected",
                                "decision": str(plan.reject_reason or "trade_plan_invalid"),
                                "action": result.action,
                                "regime": result.regime,
                                "radar_state": result.radar_state,
                                "confidence_hint": result.confidence_hint,
                                "scores": result.scores,
                                "setup_quality": result.setup_quality,
                                "setup_decision": result.setup_decision,
                                "reason": result.reason,
                                "plan": {
                                    "net_pnl_tp1": plan.net_pnl_tp1,
                                    "net_pnl_tp2": plan.net_pnl_tp2,
                                    "net_pnl_stop": plan.net_pnl_stop,
                                    "net_rr_tp2": plan.net_rr_tp2,
                                    "required_margin": plan.required_margin,
                                    "reject_reason": plan.reject_reason,
                                },
                            },
                        )
                    )
                    db.flush()
                continue

            # (#tp-reachability-2026-08-03, переписан 24.08.2026) Бывает ли
            # заявленная награда достаточно часто, чтобы заявленный RR окупался.
            # Гейт входа min_rr_tp2 пропускает сделку по геометрии — если до TP2
            # почти никогда не доходят, геометрии не существует.
            #
            # Проверяем TP2, а не TP1: раньше проверяли точку частичной фиксации,
            # а решение принимается по плечу TP2. Дистанции считаем от того же
            # entry_price, от которого план считал RR.
            # (#market-path-2026-12-04) Решение — по ходу цены после похожих
            # входов: окупается ли лестница ЭТОГО плана. Оценка по журналу MFE
            # ниже остаётся диагностикой (tp_reach) и ничего не блокирует: её
            # частоты занижены нашими же выходами.
            try:
                _tp_reach_market = tp_reachability.evaluate_market(
                    db, regime=str(getattr(result, "regime", "") or ""), side=result.action,
                    entry=entry_price, stop=stop, tp1=tp1, tp2=tp2, cost_pct=_cost_pct,
                )
            except Exception as exc:  # noqa: BLE001 — fail-open
                _tp_reach_market = {"method": "market_path", "evaluated": False,
                                    "blocks": False, "error": str(exc)[:200]}
            _tp_reach_market["tp2_cap"] = _tp2_cap
            if _tp_reach_market.get("blocks"):
                self.decisions.record(
                    db,
                    symbol=symbol,
                    status="blocked",
                    decision="plan_negative_on_market_paths",
                    action=result.action,
                    regime=str(getattr(result, "regime", "") or ""),
                    radar_state=getattr(result, "radar_state", None),
                    confidence_hint=getattr(result, "confidence_hint", None),
                    payload=_tp_reach_market,
                )
                db.flush()
                continue

            _tp1_dist_pct = self._dist_pct(entry_price, tp1)
            _tp2_dist_pct = self._dist_pct(entry_price, tp2)
            _tp_reach = tp_reachability.evaluate(
                symbol=symbol,
                regime=str(getattr(result, "regime", "") or ""),
                tp1_dist_pct=_tp1_dist_pct,
                tp2_dist_pct=_tp2_dist_pct,
                net_rr_tp2=getattr(plan, "net_rr_tp2", None),
            )

            # (#momentum-late-2026-09-12) Импульс 15m уже смотрит по тренду —
            # ход случился. В shadow только вердикт в план, в enforce вход не
            # открывается. Разбор и цифры — в services/momentum_gate.py.
            _momentum = momentum_gate.evaluate(str(getattr(result, "reason", "") or ""))
            if _momentum and _momentum.get("blocks"):
                self.decisions.record(
                    db,
                    symbol=symbol,
                    status="blocked",
                    decision="momentum_aligned_late_entry",
                    action=result.action,
                    regime=str(getattr(result, "regime", "") or ""),
                    radar_state=getattr(result, "radar_state", None),
                    confidence_hint=getattr(result, "confidence_hint", None),
                    payload=_momentum,
                )
                db.flush()
                continue

            # (#session-gate-2026-12-17) Окна входа по времени: asia (00–08 UTC)
            # и sun_mon (вс и пн UTC). В shadow только вердикт в план, в enforce
            # вход в окнах частей SESSION_GATE_PARTS не открывается. Разбор,
            # цифры и правило проверки — в services/session_gate.py.
            _session = session_gate.evaluate(datetime.now(timezone.utc))
            if _session and _session.get("blocks"):
                self.decisions.record(
                    db,
                    symbol=symbol,
                    status="blocked",
                    decision="blocked_session_gate",
                    action=result.action,
                    regime=str(getattr(result, "regime", "") or ""),
                    radar_state=getattr(result, "radar_state", None),
                    confidence_hint=getattr(result, "confidence_hint", None),
                    payload=_session,
                )
                db.flush()
                continue

            performance = self.symbol_performance_guard.analyze(
                db=db,
                bot_id=bot.id,
                symbol=symbol,
                lookback=int(getattr(settings, "SYMBOL_PERF_LOOKBACK", 12)),
            )

            if not performance.allowed:
                await self.broadcast.send_owner_alert(
                    "INTELLIGENCE PERFORMANCE BLOCKED",
                    (
                        f"{symbol} {result.action}\n"
                        f"Reason: {performance.reason}\n"
                        f"Closed: {performance.closed_count}\n"
                        f"Winrate: {performance.winrate}%\n"
                        f"Total net PnL: {performance.total_net_pnl} USDT\n"
                        f"Losing streak: {performance.losing_streak}\n"
                        f"Failed setup count: {performance.failed_setup_count}\n"
                        f"Positive→negative: {performance.positive_then_negative_count}"
                    ),
                )
                db.add(
                    IntelligenceEvent(
                        symbol=symbol,
                        status="blocked",
                        decision=performance.reason,
                        action=result.action,
                        regime=result.regime,
                        radar_state=result.radar_state,
                        confidence_hint=result.confidence_hint,
                        setup_score=result.setup_quality.get("final_score", 0.0) if result.setup_quality else 0.0,
                        payload_json={
                            "symbol": symbol,
                            "status": "blocked",
                            "decision": performance.reason,
                            "action": result.action,
                            "regime": result.regime,
                            "radar_state": result.radar_state,
                            "confidence_hint": result.confidence_hint,
                            "scores": result.scores,
                            "setup_quality": result.setup_quality,
                            "setup_decision": result.setup_decision,
                            "reason": result.reason,
                            "performance_guard": performance.to_payload(),
                        },
                    )
                )
                db.flush()
                continue

            production_decision = self.production_gate.check(
                grade=grade,
                setup_score=setup_score,
                effective_confidence=effective_confidence,
                net_rr_tp1=plan.net_rr_tp1,
                net_rr_tp2=plan.net_rr_tp2,
                priority_score=100.0,
            )

            if not is_range and not production_decision.allowed:
                db.add(
                    IntelligenceEvent(
                        symbol=symbol,
                        status="rejected",
                        decision=production_decision.reason,
                        action=result.action,
                        regime=result.regime,
                        radar_state=result.radar_state,
                        confidence_hint=result.confidence_hint,
                        setup_score=result.setup_quality.get("final_score", 0.0) if result.setup_quality else 0.0,
                        payload_json={
                            "symbol": symbol,
                            "status": "rejected",
                            "decision": production_decision.reason,
                            "action": result.action,
                            "regime": result.regime,
                            "radar_state": result.radar_state,
                            "confidence_hint": result.confidence_hint,
                            "scores": result.scores,
                            "setup_quality": result.setup_quality,
                            "setup_decision": result.setup_decision,
                            "reason": result.reason,
                            "plan": {
                                "qty": plan.qty,
                                "required_margin": plan.required_margin,
                                "net_pnl_tp1": plan.net_pnl_tp1,
                                "net_pnl_tp2": plan.net_pnl_tp2,
                                "net_pnl_stop": plan.net_pnl_stop,
                                "net_rr_tp1": plan.net_rr_tp1,
                                "net_rr_tp2": plan.net_rr_tp2,
                            },
                            "production_gate": production_decision.payload,
                        },
                    )
                )
                db.flush()
                continue

            policy_profile = self.symbol_performance_guard.policy_profile(performance)
            policy_decision = self._check_symbol_policy_profile(policy_profile, production_decision.payload)
            if not is_range and not policy_decision["allowed"]:
                db.add(
                    IntelligenceEvent(
                        symbol=symbol,
                        status="rejected",
                        decision=policy_decision["reason"],
                        action=result.action,
                        regime=result.regime,
                        radar_state=result.radar_state,
                        confidence_hint=result.confidence_hint,
                        setup_score=result.setup_quality.get("final_score", 0.0) if result.setup_quality else 0.0,
                        payload_json={
                            "symbol": symbol,
                            "status": "rejected",
                            "decision": policy_decision["reason"],
                            "action": result.action,
                            "regime": result.regime,
                            "radar_state": result.radar_state,
                            "confidence_hint": result.confidence_hint,
                            "scores": result.scores,
                            "setup_quality": result.setup_quality,
                            "setup_decision": result.setup_decision,
                            "reason": result.reason,
                            "performance_guard": performance.to_payload(),
                            "symbol_policy_profile": policy_profile,
                            "symbol_policy_check": policy_decision,
                            "production_gate": production_decision.payload,
                        },
                    )
                )
                db.flush()
                continue

            # (#rsi-dynamic-2026-07-27) Поздний вход по RSI режет размер, а не
            # запрещает сделку. Признак приходит комментарием из intelligence:
            # `*_late_entry` означает зону между динамическим порогом и жёстким
            # блоком — сильный тренд имеет право быть перекупленным, но входить
            # в него в верхней части движения нужно меньшим размером.
            _sq = getattr(result, "setup_quality", None) or {}
            _comment = str(_sq.get("comment") or "") if isinstance(_sq, dict) else ""
            _late = _comment.endswith("_late_entry")
            _late_mult = (
                float(getattr(settings, "RSI_LATE_ENTRY_RISK_MULTIPLIER", 0.55))
                if _late else 1.0
            )
            performance_adjustment = self._apply_symbol_performance_adjustment(
                plan, performance,
                extra_multiplier=_late_mult,
                extra_reason=_comment if _late else None,
            )
            performance_adjustment["policy_profile"] = policy_profile
            if float(plan.qty or 0) <= 0:
                continue

            # Эквити для сайзинга/экспозиции: в LIVE — реальный свободный USDT счёта
            # исполнения (растёт с пополнениями/прибылью); в paper — RISK_EQUITY_USDT.
            try:
                from services.live_executor import LIVE_EXECUTOR
                _equity_usdt = LIVE_EXECUTOR.effective_equity_usdt()
            except Exception:
                _equity_usdt = float(getattr(settings, "RISK_EQUITY_USDT", balance_usdt))

            exposure_result = self.exposure_guard.check_before_publish(
                db=db,
                bot_id=bot.id,
                symbol=symbol,
                required_margin=float(plan.required_margin or 0),
                equity_usdt=_equity_usdt,
                max_used_margin_pct=float(getattr(settings, "MAX_USED_MARGIN_PCT", 0.85)),
                max_active_signals=int(getattr(settings, "MAX_ACTIVE_SIGNALS", 2)),
                max_active_per_symbol=int(getattr(settings, "MAX_ACTIVE_SIGNALS_PER_SYMBOL", 1)),
                side=result.action,
                max_same_direction_cluster=(
                    int(getattr(settings, "CORR_CLUSTER_MAX_SAME_DIR", 2))
                    if bool(getattr(settings, "CORR_CLUSTER_ENABLED", True)) else 0
                ),
                cluster_symbols=(
                    {s.strip().upper() for s in str(getattr(settings, "CORR_CLUSTER_SYMBOLS", "")).split(",") if s.strip()}
                    or None
                ),
                # (#engine-slots-2026-08-03) Лимит направления считается ВНУТРИ
                # движка. Иначе занятый слот одного закрывает вход другому: на
                # медвежьем рынке trend_down забирал оба шортовых слота первым, и
                # CRT блокировался в 24 случаях из 44 при лучшем ожидании.
                engine=(
                    ExposureGuard.engine_of_regime(str(getattr(result, "regime", "") or ""))
                    if bool(getattr(settings, "CORR_CLUSTER_PER_ENGINE", True)) else None
                ),
                portfolio_max_same_direction=(
                    int(getattr(settings, "CORR_CLUSTER_PORTFOLIO_MAX_SAME_DIR", 5))
                    if bool(getattr(settings, "CORR_CLUSTER_ENABLED", True)) else 0
                ),
            )

            if bool(getattr(settings, "ANTI_DRAIN_ENABLED", True)):
                anti_cfg = AntiDrainConfig(
                    min_confidence=float(getattr(settings, "ANTI_DRAIN_MIN_CONFIDENCE", 55.0)),
                    min_net_rr_tp1=float(getattr(settings, "SCALP_ANTI_DRAIN_MIN_NET_RR_TP1", 0.40) if is_range else getattr(settings, "ANTI_DRAIN_MIN_NET_RR_TP1", 0.40)),
                    min_net_rr_tp2=float(getattr(settings, "SCALP_ANTI_DRAIN_MIN_NET_RR_TP2", 0.85) if is_range else getattr(settings, "ANTI_DRAIN_MIN_NET_RR_TP2", 0.85)),
                    min_expected_edge_after_costs_usdt=float(getattr(settings, "SCALP_ANTI_DRAIN_MIN_EDGE_AFTER_COSTS_USDT", 0.0) if is_range else getattr(settings, "ANTI_DRAIN_MIN_EDGE_AFTER_COSTS_USDT", 0.80)),
                    min_expected_edge_after_costs_pct=float(getattr(settings, "SCALP_ANTI_DRAIN_MIN_EDGE_AFTER_COSTS_PCT", 0.0) if is_range else getattr(settings, "ANTI_DRAIN_MIN_EDGE_AFTER_COSTS_PCT", 0.0)),
                    # Динамический бюджет ВЛАДЕЕТ пер-позишн размером: одинокий
                    # кандидат может занять всю free (до 70%), поэтому пер-позишн
                    # кап поднимаем до общего потолка — иначе anti-drain срежет его
                    # как blocked_position_margin_limit. Сумму по-прежнему держит
                    # общий max_used_margin_pct (70%).
                    max_position_margin_pct=(
                        float(getattr(settings, "ANTI_DRAIN_POSITION_MAX_USED_MARGIN_PCT", 70.0))
                        if (dyn_alloc and dyn_budget and not is_range)
                        else float(getattr(settings, "SCALP_ANTI_DRAIN_MAX_POSITION_MARGIN_PCT", 20.0) if is_range else getattr(settings, "ANTI_DRAIN_POSITION_MAX_MARGIN_PCT", 35.0))
                    ),
                    max_used_margin_pct=float(getattr(settings, "ANTI_DRAIN_MAX_USED_MARGIN_PCT", 30.0) if is_range else getattr(settings, "ANTI_DRAIN_POSITION_MAX_USED_MARGIN_PCT", 70.0)),
                    max_open_positions=int(getattr(settings, "ANTI_DRAIN_MAX_OPEN_POSITIONS", 2)),
                    max_active_signals_per_symbol=int(getattr(settings, "ANTI_DRAIN_MAX_ACTIVE_PER_SYMBOL", 1)),
                    max_daily_loss_pct=float(getattr(settings, "ANTI_DRAIN_MAX_DAILY_LOSS_PCT", 3.0)),
                    max_drawdown_pct=float(getattr(settings, "ANTI_DRAIN_MAX_DRAWDOWN_PCT", 12.0)),
                    # POSITION (trend): тренд растянут и перегрет by design, награда
                    # на TP2 → снимаем scalp-эровские блоки. Для range/scalp/crt — как было.
                    block_weak_structure=bool(is_range),
                    # НЕ покупаем перегретую вершину / не шортим перепроданное дно
                    # ни в одном профиле — рынок доказал (6 трендовых лонгов на
                    # RSI 77–88 → −17.5 при развороте). Тренд берём на откатах.
                    block_long_overheated=True,
                    block_short_oversold=True,
                    # Экономику судим по TP2 (runner) для ВСЕХ профилей: TP1 = точка
                    # де-риска, она BY DESIGN < стопа (особенно у скальпа: TP1 0.40 <
                    # стоп 0.65). Раньше is_range судился по TP1 → каждый скальп падал
                    # blocked_bad_trade_economics даже после софта $-флоров. Награда
                    # везде на TP2 → его и судим.
                    economics_use_tp2=True,
                    # (#leak-cost-bleed) TP1-нетто не под водой после издержек.
                    min_net_pnl_tp1_usdt=float(getattr(settings, "ANTI_DRAIN_MIN_NET_PNL_TP1_USDT", 0.0)),
                )
                anti_allowed, anti_reason = should_open_signal(
                    {
                        "symbol": symbol,
                        "side": result.action,
                        "grade": grade,
                        "confidence": effective_confidence,
                        "rationale": str(result.reason or ""),
                        "required_margin": plan.required_margin,
                        "net_rr_tp1": plan.net_rr_tp1,
                        "net_rr_tp2": plan.net_rr_tp2,
                        "net_pnl_tp1": plan.net_pnl_tp1,
                        "net_pnl_tp2": plan.net_pnl_tp2,
                        "net_pnl_stop": plan.net_pnl_stop,
                    },
                    {
                        "equity_usdt": _equity_usdt,
                        "used_margin_usdt": float(exposure_result.used_margin or 0),
                        "daily_pnl_usdt": -abs(float(daily_loss_pct or 0)) * float(balance_usdt) / 100.0,
                        "drawdown_pct": float(drawdown_pct or 0),
                        "open_positions_count": len(open_positions),
                        "active_signals_by_symbol": {symbol: int(exposure_result.active_symbol_signals_count or 0)},
                    },
                    anti_cfg,
                )
                if not anti_allowed:
                    if not self._should_record_block_event(db, symbol, anti_reason):
                        continue
                    db.add(
                        IntelligenceEvent(
                            symbol=symbol,
                            status="blocked",
                            decision=anti_reason,
                            action=result.action,
                            regime=result.regime,
                            radar_state=result.radar_state,
                            confidence_hint=result.confidence_hint,
                            setup_score=result.setup_quality.get("final_score", 0.0) if result.setup_quality else 0.0,
                            # (#anti-drain-figures-2026-09-08) Раньше здесь были
                            # только символ и код причины. Все остальные гейты
                            # печатают свои числа (`adx=12.2<20.00`,
                            # `obi=-0.651`), а этот молчал — и разобрать
                            # `blocked_position_margin_limit` по ленте было
                            # нечем, приходилось спрашивать, сколько же он
                            # хотел. Величины лежат прямо здесь, в области
                            # видимости, и просто не доезжали до записи.
                            payload_json={
                                "symbol": symbol, "status": "blocked",
                                "decision": anti_reason, "anti_drain": True,
                                "checked": {
                                    "equity_usdt": round(float(_equity_usdt or 0), 2),
                                    "required_margin_usdt": round(float(plan.required_margin or 0), 2),
                                    "required_margin_pct": (
                                        round(float(plan.required_margin or 0) / float(_equity_usdt) * 100, 2)
                                        if _equity_usdt else None
                                    ),
                                    "max_position_margin_pct": anti_cfg.max_position_margin_pct,
                                    "used_margin_usdt": round(float(exposure_result.used_margin or 0), 2),
                                    "max_used_margin_pct": anti_cfg.max_used_margin_pct,
                                    "open_positions": len(open_positions),
                                    "max_open_positions": anti_cfg.max_open_positions,
                                    "confidence": round(float(effective_confidence or 0), 2),
                                    "min_confidence": anti_cfg.min_confidence,
                                    "net_rr_tp1": plan.net_rr_tp1,
                                    "net_rr_tp2": plan.net_rr_tp2,
                                    # Кап, которым СТРОИЛСЯ план. Если он выше
                                    # max_position_margin_pct, между ними мёртвая
                                    # полоса: план строится и всегда отвергается.
                                    "sizing_budget_usdt": (
                                        round(float(_pos_margin_cap), 2) if _pos_margin_cap else None
                                    ),
                                },
                            },
                        )
                    )
                    db.flush()
                    continue

            if not exposure_result.allowed:
                await self.broadcast.send_owner_alert(
                    "INTELLIGENCE EXPOSURE BLOCKED",
                    (
                        f"{symbol} {result.action}\n"
                        f"Reason: {exposure_result.reason}\n"
                        f"Required margin: {exposure_result.required_margin} USDT\n"
                        f"Used margin: {exposure_result.used_margin} USDT\n"
                        f"Free margin: {exposure_result.free_margin} USDT\n"
                        f"Max allowed margin: {exposure_result.max_allowed_margin} USDT\n"
                        f"Active signals: {exposure_result.active_signals_count}\n"
                        f"Active symbol signals: {exposure_result.active_symbol_signals_count}"
                    )
                )

                event = IntelligenceEvent(
                    symbol=symbol,
                    status="blocked",
                    decision=exposure_result.reason,
                    action=result.action,
                    regime=result.regime,
                    radar_state=result.radar_state,
                    confidence_hint=result.confidence_hint,
                    setup_score=result.setup_quality.get("final_score", 0.0) if result.setup_quality else 0.0,
                    payload_json={
                        "symbol": symbol,
                        "status": "blocked",
                        "decision": exposure_result.reason,
                        "action": result.action,
                        "regime": result.regime,
                        "radar_state": result.radar_state,
                        "confidence_hint": result.confidence_hint,
                        "scores": result.scores,
                        "setup_quality": result.setup_quality,
                        "setup_decision": result.setup_decision,
                        "reason": result.reason,
                        "exposure": {
                            "allowed": exposure_result.allowed,
                            "reason": exposure_result.reason,
                            "active_signals_count": exposure_result.active_signals_count,
                            "active_symbol_signals_count": exposure_result.active_symbol_signals_count,
                            "used_margin": exposure_result.used_margin,
                            "max_allowed_margin": exposure_result.max_allowed_margin,
                            "free_margin": exposure_result.free_margin,
                            "required_margin": exposure_result.required_margin,
                        },
                    },
                )

                db.add(event)
                db.flush()
                continue

            # ── Re-entry cooldown (#churn) ────────────────────────────────────
            # Не открываем ту же сторону того же символа сразу после закрытия
            # (особенно после стопа): закрылись в минус → тут же снова → churn,
            # двойные комиссии, возврат к началу. Машинка ReEntryCooldownGuard
            # уже была, но висела только на /priority — подключаем в авто-цикл.
            if bool(getattr(settings, "REENTRY_COOLDOWN_ENABLED", True)):
                cooldown = ReEntryCooldownGuard().check(
                    db=db,
                    bot_id=bot.id,
                    symbol=symbol,
                    side=result.action,
                    current_priority_score=float(production_decision.payload.get("priority_score", 0) or 0),
                    current_setup_score=float(result.setup_quality.get("final_score", 0) if result.setup_quality else 0),
                    current_rr_tp2=float(plan.net_rr_tp2 or 0),
                    # Карантин — за повтор СВОЕГО сетапа, не за чужой стоп по
                    # тому же символу (#engine-slots-2026-08-03).
                    engine=(
                        ExposureGuard.engine_of_regime(str(getattr(result, "regime", "") or ""))
                        if bool(getattr(settings, "REENTRY_COOLDOWN_PER_ENGINE", True)) else None
                    ),
                    # (#reentry-adverse-price-2026-07-25) цена нужна, чтобы не
                    # перезаходить дороже собственного выхода внутри чурн-зоны.
                    entry_price=float(getattr(plan, "entry_price", 0) or 0) or None,
                )
                if not cooldown.allowed:
                    if not self._should_record_block_event(db, symbol, cooldown.reason):
                        continue
                    db.add(
                        IntelligenceEvent(
                            symbol=symbol,
                            status="blocked",
                            decision=cooldown.reason,
                            action=result.action,
                            regime=result.regime,
                            radar_state=result.radar_state,
                            confidence_hint=result.confidence_hint,
                            setup_score=result.setup_quality.get("final_score", 0.0) if result.setup_quality else 0.0,
                            payload_json={"symbol": symbol, "status": "blocked", "decision": cooldown.reason, "reentry_cooldown": cooldown.payload},
                        )
                    )
                    db.flush()
                    continue

            # ── ML-слой (control plane, fail-open, default ML_MODE=off) ───────
            # off → passthrough (ничего). shadow/advisory → только лог ml_score.
            # full_auto → block/масштаб размера в guardrails. Любой сбой → как
            # rule-based (ML не на крит-пути, не мешает live).
            # ── ML-слой (control plane, fail-open, default ML_MODE=off) ───────
            # КРИТИЧЕСКИЙ ФИКС: Передаем реальные локальные переменные вместо ошибочных полей plan
            ml_eval = {"mode": "off", "ml_score": None, "action": "passthrough",
                       "allow": True, "size_multiplier": 1.0}
            try:
                _ml_depth = {}
                try:
                    ob_snap = ORDERBOOK_STORE.snapshot(symbol)
                    if ob_snap:
                        _ml_depth = OrderBookAnalyzer.analyze(
                            ob_snap,
                            levels=int(getattr(settings, "OB_DEPTH_LEVELS", 10)),
                        ).as_dict()
                        _ml_depth["exchange"] = ob_feed_exchange()
                except Exception:
                    _ml_depth = {}
                # (#ml-call-outside-except-2026-11-26) Вызов в теле ВНЕШНЕГО try.
                # Внутри except внутреннего он выполнялся только при сбое стакана,
                # а в нормальном пути ml_eval оставался mode=off — скор не считался,
                # вектор не логировался, logged=0 при живом логгере.
                _ml_regime = str(result.regime or "")
                ml_eval = self.ml_controller.evaluate_candidate({
                    "confidence": effective_confidence,
                    "grade": grade,
                    "side": result.action,
                    "regime": result.regime,
                    "net_rr_tp1": plan.net_rr_tp1,
                    "net_rr_tp2": plan.net_rr_tp2,
                    "entry_depth": _ml_depth,
                    "stop_price": float(stop),
                    "required_margin": float(plan.required_margin or 0.0),
                    "lifecycle": {"entry_price": float(entry_price)},
                    "rationale": f"intelligence_{result.reason}",
                    "trade_mode": "scalp" if _ml_regime in ("range", "scalp") else "trend",
                    # (#ml-serve-parity-2026-11-26) Без этих трёх полей 5 из 13 фич
                    # v7 на входе — константа 0: entry_zone даёт midpoint для
                    # stop_distance_pct (zone_mid не читает lifecycle), tz_shadow —
                    # di_spread/adx14/adx_delta, trend_trigger — extension_atr.
                    "entry_zone": {"from": float(entry_from), "to": float(entry_to)},
                    # Вердикты только про ТЕКУЩИЙ режим: после cascade-fallback
                    # result подменён на range/crt, а _tz/_trigger остались
                    # от трендового кандидата.
                    "tz_shadow": (
                        _tz.as_dict()
                        if str(getattr(_tz, "regime", "")) == _ml_regime else None
                    ),
                    "trend_trigger": (
                        _trigger.as_dict()
                        if str(getattr(_trigger, "regime", "")) == _ml_regime else None
                    ),
                })
            except Exception as exc:
                logger.error(f"[ROBOT_LOOP ML INTEGRATION ERROR] symbol={symbol}: {exc}", exc_info=True)
                ml_eval = {"mode": "off", "ml_score": None, "action": "passthrough",
                           "allow": True, "size_multiplier": 1.0}


            if ml_eval.get("action") == "block" and not ml_eval.get("allow", True):
                # (#ml-explore-2026-07-09) Exploration-квота НА PAPER: каждый N-й
                # заблокированный кандидат открывается микро-пробой ради разметки —
                # иначе датасет пополняется только score>=порога (селекционное
                # смещение) и retrain деградирует. На live — гейт без исключений.
                _explore = False
                if (
                    bool(getattr(settings, "ML_EXPLORE_ENABLED", True))
                    and not settings.is_live_enabled
                ):
                    self._ml_block_seq = int(getattr(self, "_ml_block_seq", 0)) + 1
                    _every_n = max(int(getattr(settings, "ML_EXPLORE_EVERY_N", 3)), 1)
                    _explore = (self._ml_block_seq % _every_n) == 0
                if not _explore:
                    db.add(IntelligenceEvent(
                        symbol=symbol, status="blocked", decision="blocked_by_ml",
                        action=result.action, regime=result.regime, radar_state=result.radar_state,
                        confidence_hint=result.confidence_hint,
                        setup_score=result.setup_quality.get("final_score", 0.0) if result.setup_quality else 0.0,
                        payload_json={"symbol": symbol, "status": "blocked", "decision": "blocked_by_ml", "ml": ml_eval},
                    ))
                    db.flush()
                    continue
                # Проба: пропускаем с микро-размером и явной пометкой в plan_json.ml
                ml_eval = {
                    **ml_eval,
                    "action": "size",
                    "allow": True,
                    "size_multiplier": float(getattr(settings, "ML_EXPLORE_SIZE_MULT", 0.5)),
                    "explore": True,
                    "reason": f"ml_explore_probe:{ml_eval.get('reason')}",
                }
            # ── Conviction sizing: ГРЕЙД × ML ────────────────────────────────
            # Грейд — публичная ось уверенности (виден подписчикам): A/A+ несёт
            # полный бюджет, B капается DYNAMIC_MARGIN_B_CAP_PCT_OF_FREE.
            # ML — приватный модулятор риска, но ТОЛЬКО в режимах, которым
            # владелец дал право трогать деньги. В shadow ml_score считается и
            # пишется в plan_json для валидации, а размер обязан остаться таким,
            # каким его дал rule-based: иначе shadow-отчёт сравнивает предсказание
            # с исходом сделки, размер которой это же предсказание и изменило.
            _ml_may_size = str(ml_eval.get("mode") or "off").lower() in ("advisory", "full_auto")
            _grade_mult = 1.0 if str(grade or "").upper() in ("A", "A+") \
                else float(getattr(settings, "DYNAMIC_MARGIN_B_CAP_PCT_OF_FREE", 0.5))
            _ml_mult = 1.0
            _ml_score = ml_eval.get("ml_score")
            if (
                _ml_may_size
                and bool(getattr(settings, "ML_SIZE_ALLOC_ENABLED", True))
                and _ml_score is not None
            ):
                _ml_mult = 1.0 if float(_ml_score) >= float(getattr(settings, "ML_SIZE_FULL_MIN_SCORE", 0.45)) \
                    else float(getattr(settings, "ML_SIZE_LOW_MULT", 0.5))
            _conv = min(_grade_mult, _ml_mult) if not is_range else 1.0
            # full_auto guardrails и explore-проба масштабируют дополнительно
            # (только вниз). Обе ветки существуют лишь в режимах, где ML имеет
            # право на размер, либо это явная микро-проба на бумаге.
            if ml_eval.get("action") == "size" and (_ml_may_size or ml_eval.get("explore")):
                _m = float(ml_eval.get("size_multiplier", 1.0) or 1.0)
                if _m > 0:
                    _conv *= _m
            _conv = max(0.0, min(_conv, 1.0))

            # ── Ось режима: размер от фактического ожидания сетапа ────────────
            # (#regime-sizing-2026-07-30) Грейд и ML судят об ОТДЕЛЬНОЙ сделке.
            # Ни один из них не отвечает на вопрос, зарабатывает ли этот КЛАСС
            # входов вообще: на 302 закрытых весь минус системы сидел в
            # trend_up_candidate (−0.169 R на сделку, устойчиво на обеих
            # половинах выборки), и при этом именно он нёс самый большой размер.
            #
            # Множитель перемножается, а не берётся минимумом: «плохой режим» и
            # «слабый грейд» — независимые основания уменьшить ставку, и их
            # совпадение обязано резать сильнее каждого по отдельности.
            #
            # Ось применяется и к is_range-режимам, которые обходят грейд/ML:
            # scalp по этим же данным отрицателен (−0.124 R) и без неё остался
            # бы единственным нерегулируемым классом.
            _regime_sizing = self.regime_sizer.evaluate(
                db, getattr(result, "regime", None), bot_id=bot.id
            )
            _regime_mult = float(_regime_sizing.multiplier or 1.0)
            if _regime_mult != 1.0:
                _conv = max(0.0, min(_conv * _regime_mult, 1.0))

            _sizing_debug = {
                "grade": str(grade or ""),
                "grade_mult": _grade_mult,
                "ml_score": _ml_score,
                "ml_mult": _ml_mult,
                "ml_mode": str(ml_eval.get("mode") or "off"),
                "ml_may_size": _ml_may_size,
                "regime_mult": _regime_mult,
                "regime_expectancy": _regime_sizing.as_dict(),
                "conviction": round(_conv, 4),
                "dyn_budget_usdt": dyn_budget,
            }
            if abs(_conv - 1.0) > 1e-9:
                plan.qty = round(float(plan.qty) * _conv, 6)
                plan.required_margin = round(float(plan.required_margin) * _conv, 6)
                # (#conv-pnl-rescale-2026-07-11) Долларовая экономика ЛИНЕЙНА по qty
                # (gross и комиссии ∝ нотионалу) — масштабируем вместе с размером.
                # Раньше net_pnl_tp1/tp2/stop оставались от ПОЛНОЙ позиции: #230
                # показывал «TP1: 3.07$» при реальной позиции 0.469× (честно 1.44$),
                # а fallback-пути закрытия могли завысить PnL. RR-поля не трогаем —
                # отношения от масштаба не зависят.
                for _pf in ("net_pnl_tp1", "net_pnl_tp2", "net_pnl_stop"):
                    _pv = getattr(plan, _pf, None)
                    if _pv is not None:
                        setattr(plan, _pf, round(float(_pv) * _conv, 6))

            # Снимок правил, по которым эта сделка принята. Делается ПОСЛЕ всех
            # гейтов, чтобы попали фактические пороги грейда, и ДО записи
            # сигнала — снимок обязан описывать решение, а не более поздний
            # конфиг.
            _routing = plan.routing or {}
            _fee_rate = _snapshot_fee_rate(
                symbol, _routing.get("market_type"), settings.active_exchange
            )
            _decision_config = config_snapshot(
                market_type=str(_routing.get("market_type") or ""),
                fee_rate=_fee_rate,
                leverage=_routing.get("leverage"),
                is_scalp=is_range,
                gate_thresholds=(production_decision.payload or {}).get("thresholds"),
            )

            sig = Signal(
                bot_id=bot.id,
                symbol=symbol,
                side=result.action,
                # (#okx-satellite-exchange-routing-2026-09-02) Проставляется
                # ОДИН РАЗ здесь и больше не меняется — ведение этого сигнала
                # обязано резолвить биржевой клиент по этому полю, не по
                # текущему ACTIVE_EXCHANGE (см. signal_lifecycle.py).
                exchange=settings.active_exchange,
                status="published",
                entry_zone_json={"from": entry_from, "to": entry_to},
                stop_price=stop,
                tp_json=signal_payload["tp"],
                confidence=effective_confidence,
                rationale=signal_payload["reason"],
                grade=grade,
                is_public=should_publish,
                expires_at=expires_at,

                qty=plan.qty,
                required_margin=plan.required_margin,
                net_rr_tp1=plan.net_rr_tp1,
                net_rr_tp2=plan.net_rr_tp2,
                net_pnl_tp1=plan.net_pnl_tp1,
                net_pnl_tp2=plan.net_pnl_tp2,
                net_pnl_stop=plan.net_pnl_stop,
                plan_json={
                    "qty": plan.qty,
                    "required_margin": plan.required_margin,
                    "net_pnl_tp1": plan.net_pnl_tp1,
                    "net_pnl_tp2": plan.net_pnl_tp2,
                    "net_pnl_stop": plan.net_pnl_stop,
                    "net_rr_tp1": plan.net_rr_tp1,
                    "net_rr_tp2": plan.net_rr_tp2,
                    "is_valid": plan.is_valid,
                    "reject_reason": plan.reject_reason,
                    # Рынок сделки фиксируется в момент входа: лонг — спот,
                    # шорт — дериватив. Сопровождение и выход читают отсюда,
                    # чтобы позиция закрывалась там же, где открылась, и по той
                    # же комиссии, по которой считался план.
                    "routing": plan.routing,
                    # Настройки, при которых сделка принята. Без них результат
                    # неразборчив: видно ЧТО получилось и не видно ПО КАКИМ
                    # правилам. Сделки с одним fingerprint сравнимы между собой,
                    # с разным — нет.
                    "config": _decision_config,
                    "performance_guard": performance_adjustment,
                    # ML-слой: ml_score и решение контроллера (shadow/advisory/full_auto).
                    "ml": ml_eval,
                    # (#grade-ml-sync-2026-07-09) Прозрачность сайзинга: грейд-ось ×
                    # ML-ось × бюджет цикла → почему у сделки такой размер.
                    "sizing": _sizing_debug,
                    # Режим сделки для exit-политики: trend → ride (едем движение),
                    # scalp → быстрый выход. Range-вход (Phase 2) проставит "scalp".
                    "trade_mode": "scalp" if str(result.regime or "") in ("range", "scalp") else "trend",
                    # (#ml-serve-parity-2026-11-26) Три поля, без которых 5 из 13
                    # фич v7 на входе — константа 0: entry_zone даёт midpoint для
                    # stop_distance_pct (режим zone_mid не читает lifecycle),
                    # tz_shadow — di_spread/adx14/adx_delta, trend_trigger —
                    # extension_atr. Обучение видит их в jsonl.gates, скор не видел
                    # вовсе — модель училась на одном векторе, применяла другой.
                    "entry_zone": {"from": float(entry_from), "to": float(entry_to)},
                    # Вердикты берём только если они про ТЕКУЩИЙ режим: после
                    # cascade-fallback result подменён на range/crt, а _tz/_trigger
                    # остались от трендового кандидата.
                    "tz_shadow": (
                        _tz.as_dict()
                        if str(getattr(_tz, "regime", "")) == str(result.regime or "") else None
                    ),
                    "trend_trigger": (
                        _trigger.as_dict()
                        if str(getattr(_trigger, "regime", "")) == str(result.regime or "") else None
                    ),
                    # (#entry-zone-2026-07-27) Как строилась цена входа: по рынку
                    # или перенесена к опоре в книге, и почему. Нужно, чтобы
                    # сравнивать expected fill с achievable fill постфактум.
                    "entry_zone_plan": _ez.to_payload() if _ez is not None else None,
                    # (#setup-reach-2026-07-30) Откуда взялись стоп и цель: из
                    # формулы стратегии или из измеренного разброса сетапа, и
                    # насколько уровни сдвинулись. Без этого поля постфактум
                    # нельзя отличить сделку со старой геометрией от новой, а
                    # значит нельзя и проверить, что правка сработала.
                    "setup_reach": _reach_report,
                    # (#trend-trigger-2026-07-30) Растянутость цены от EMA20 на
                    # момент входа. Правило нельзя проверить на старых данных —
                    # оно меняет ВЫБОРКУ входов, а не их обработку. Поэтому
                    # решение пишется в план: через 100 сделок можно сравнить
                    # входы с разной extension_atr и узнать, работает ли порог,
                    # вместо того чтобы догадываться.
                    # (#setup-quality-plan-2026-09-04) Разложение оценки сетапа
                    # на слагаемые. Писалось в события интеллекта, но НЕ в план
                    # сделки — поэтому весь разбор стопов по setup_quality.*
                    # молча отбрасывался за отсутствием данных, а выглядело это
                    # как «признак не разделяет группы».
                    #
                    # Важно именно разложение, а не только final_score:
                    # structure_quality считается по шкале «хорошо для лонга» и
                    # для шортов нигде не зеркалится. Пока в журнал попадала
                    # одна сумма, отличить «оценка плоха целиком» от «в ней один
                    # перевёрнутый компонент» было нечем.
                    "setup_quality": getattr(result, "setup_quality", None),
                    # (#confidence-ratchet-2026-09-04) Ноги уверенности по
                    # отдельности. В журнал шло только итоговое число, поэтому
                    # нельзя было отличить «обе ноги согласны и высоки» от
                    # «расходятся, и храповик взял большую» — а это ровно та
                    # разница, из-за которой ведро A наполнялось.
                    "confidence": _conf_details or confidence_calibration(result).as_dict(),
                    "trend_trigger": _trigger.as_dict(),
                    # (#trend-resume-2026-10-23) Тень: было ли возобновление после отката.
                    "trend_resume": self.trend_resume.snapshot(symbol, result.action),
                    # (#tz-shadow-2026-08-03) Условия входа по ТЗ — ADX, Stoch RSI,
                    # OBV. Режим задаётся TZ_MODE; при enforce блокируют только
                    # беспороговые условия и только на достаточной выборке.
                    "tz_shadow": {**_tz.as_dict(), "enforce_reason": _tz_reason,
                                  "impulse_latch": _latch},
                    # (#tp-reachability-2026-08-03) Достижима ли TP1 при типичном
                    # ходе инструмента. У скальпа цель стоит на 0.8% при медианном
                    # ходе 0.391% — RR считается от геометрии, которой нет.
                    "tp_reach": _tp_reach.as_dict(),
                    "tp_reach_market": _tp_reach_market,
                    # исходный стоп: после TP1 stop_price перезаписывается замком,
                    # а траектория по свечам меряется в R исходного стопа
                    "initial_stop": stop,
                    "stop_cap": _stop_cap,
                    "stop_floor": _stop_floor,
                    # (#momentum-late-2026-09-12) Вердикт гейта импульса — и в тени.
                    "momentum_gate": _momentum,
                    # (#session-gate-2026-12-17) Окно входа по времени — и в тени.
                    "session_gate": _session,
                    # (#expectancy-2026-07-27) ПРИЧИНА ВХОДА. Раньше не писалась
                    # вовсе: разрез результата по типу сетапа был невозможен —
                    # `trend_volume_breakout_v2` и разворот от поддержки лежали в
                    # одной куче «trend». Без этого поля нельзя ответить, какой
                    # именно сетап зарабатывает, а какой кормит биржу.
                    "entry_reason": str(getattr(result, "reason", "") or "unknown"),
                    # Контекст для ML-датасета (фичи на момент входа).
                    "regime": str(result.regime or ""),
                    "radar_state": str(getattr(result, "radar_state", "") or ""),
                    # (#depth-venue-2026-09-07) Биржа книги пишется рядом с
                    # самими показаниями. Признаки входа сравнимы только внутри
                    # одной площадки: у HTX step0 полная глубина, у OKX books5
                    # пять уровней, и obi/wall_share считаются по разной. Без
                    # метки форензика смешала бы две эпохи молча — она уже берёт
                    # entry_depth.obi и entry_depth.cvd_ratio как признаки входа.
                    "entry_depth": (
                        {
                            **OrderBookAnalyzer.analyze(
                                ORDERBOOK_STORE.snapshot(symbol),
                                levels=int(getattr(settings, "OB_DEPTH_LEVELS", 10)),
                            ).as_dict(),
                            "exchange": ob_feed_exchange(),
                        }
                        if bool(getattr(settings, "ENABLE_ORDERBOOK_ENGINE", False))
                        else None
                    ),
                },
            )

            db.add(sig)
            db.flush()
            db.refresh(sig)

            await self._publish_new_signal_safely(
                db=db,
                sig=sig,
                signal_payload=signal_payload,
                effective_confidence=effective_confidence,
                grade=grade,
                is_public=should_publish,
                result=result,
            )

        # Ни один символ не дошёл до одобрения — записываем ОДНУ строку с
        # причиной по каждому. Без неё «цикл встал» и «рынок не даёт сетапов»
        # выглядят в ленте одинаково: никак.
        self.scan_reporter.report(
            db,
            self.decisions,
            reason=DECISION_SCAN_NO_CANDIDATE if _approved == 0 else None,
            payload={"symbols": len(_scan_skips), "approved": _approved,
                     "by_symbol": _scan_skips},
        )
        db.flush()


    def _check_symbol_policy_profile(self, policy_profile: dict, gate_payload: dict) -> dict:
        if not bool(policy_profile.get("publish_allowed", True)):
            return {
                "allowed": False,
                "reason": "symbol_policy_publish_blocked",
                "policy_profile": policy_profile,
            }

        thresholds = gate_payload.get("thresholds") or {}
        confidence = float(gate_payload.get("effective_confidence") or 0.0)
        rr1 = float(gate_payload.get("net_rr_tp1") or 0.0)
        rr2 = float(gate_payload.get("net_rr_tp2") or 0.0)
        confidence_delta = float(policy_profile.get("min_confidence_delta") or 0.0)
        rr_delta = float(policy_profile.get("min_rr_delta") or 0.0)

        required_confidence = float(thresholds.get("min_confidence") or 0.0) + confidence_delta
        required_rr1 = float(thresholds.get("min_rr_tp1") or 0.0) + rr_delta
        required_rr2 = float(thresholds.get("min_rr_tp2") or 0.0) + rr_delta

        payload = {
            "allowed": True,
            "reason": "symbol_policy_passed",
            "policy_profile": policy_profile,
            "required_confidence": round(required_confidence, 4),
            "required_rr_tp1": round(required_rr1, 4),
            "required_rr_tp2": round(required_rr2, 4),
            "actual_confidence": confidence,
            "actual_rr_tp1": rr1,
            "actual_rr_tp2": rr2,
        }

        if confidence < required_confidence:
            return {**payload, "allowed": False, "reason": "symbol_policy_confidence_too_low"}
        if rr1 < required_rr1:
            return {**payload, "allowed": False, "reason": "symbol_policy_rr_tp1_too_low"}
        if rr2 < required_rr2:
            return {**payload, "allowed": False, "reason": "symbol_policy_rr_tp2_too_low"}

        return payload

    @staticmethod
    def _dist_pct(entry_price, level) -> float | None:
        """Дистанция до уровня в процентах от входа.

        Считается от того же `entry_price`, от которого план считал RR: гейт
        достижимости сравнивает частоту достижения с порогом, выведенным из
        этого RR, и брать разные базы для двух половин одного сравнения нельзя.
        """
        try:
            if entry_price and level:
                return abs(float(level) - float(entry_price)) / float(entry_price) * 100.0
        except (TypeError, ValueError, ZeroDivisionError):
            return None
        return None

    def _round_price(self, symbol: str, price: float) -> float:
        """Цена в точность биржи. Уровень, пересчитанный статистикой, обязан
        быть выставимым ордером: иначе стоп «0.7314159» уедет при отправке, и
        фактический риск разойдётся с тем, который посчитал план."""
        try:
            return float(self.trade_plan_builder.htx.price_to_precision(symbol, price))
        except Exception:  # noqa: BLE001
            return float(price)

    def _apply_symbol_performance_adjustment(self, plan, performance,
                                             extra_multiplier: float = 1.0,
                                             extra_reason: str | None = None) -> dict:
        # (#rsi-dynamic-2026-07-27) `extra_multiplier` — штраф за поздний вход по
        # RSI. Множители перемножаются, а не выбирается минимальный: это разные
        # независимые основания уменьшить размер (история символа и точка входа
        # в движении), и совпадение обоих должно резать сильнее каждого.
        multiplier = float(getattr(performance, "risk_multiplier", 1.0) or 1.0)
        extra_multiplier = float(extra_multiplier or 1.0)
        if extra_multiplier != 1.0:
            multiplier = round(multiplier * extra_multiplier, 6)
        original = {
            "qty": float(plan.qty or 0),
            "required_margin": float(plan.required_margin or 0),
            "net_pnl_tp1": float(plan.net_pnl_tp1 or 0),
            "net_pnl_tp2": float(plan.net_pnl_tp2 or 0),
            "net_pnl_stop": float(plan.net_pnl_stop or 0),
        }

        plan.qty = round(original["qty"] * multiplier, 6)
        plan.required_margin = round(original["required_margin"] * multiplier, 6)
        plan.net_pnl_tp1 = round(original["net_pnl_tp1"] * multiplier, 6)
        plan.net_pnl_tp2 = round(original["net_pnl_tp2"] * multiplier, 6)
        plan.net_pnl_stop = round(original["net_pnl_stop"] * multiplier, 6)

        return {
            "allowed": bool(getattr(performance, "allowed", True)),
            "reason": getattr(performance, "reason", "symbol_performance_ok"),
            "risk_multiplier": multiplier,
            "late_entry_multiplier": extra_multiplier if extra_multiplier != 1.0 else None,
            "late_entry_reason": extra_reason,
            "symbol": getattr(performance, "symbol", None),
            "classification": "reduced" if multiplier < 1.0 else "ok",
            "original": original,
            "adjusted": {
                "qty": plan.qty,
                "required_margin": plan.required_margin,
                "net_pnl_tp1": plan.net_pnl_tp1,
                "net_pnl_tp2": plan.net_pnl_tp2,
                "net_pnl_stop": plan.net_pnl_stop,
            },
        }

    # ── Динамическое распределение маржи по кандидатам цикла ──────────────────
    def _ready_candidate_check(self, db, bot, symbol, result, balance_usdt) -> bool:
        """Size-INDEPENDENT предикат: прошёл бы кандидат гейты (без маржевых).
        Без side-effects — только для ПОДСЧЁТА конкурентов за маржу. Маржевые
        гейты (exposure/anti-drain) опускаем: их удовлетворяет сам дележ. Лучше
        чуть пере-считать (консервативно — меньше бюджет на сделку), чем недосчитать.
        Любая ошибка → не считаем (fail-safe)."""
        try:
            if result is None or result.action == "hold" or result.setup_decision != "approve":
                return False
            is_range = str(getattr(result, "regime", "")) in ("range", "crt", "scalp")
            if result.action == "short" and not settings.ALLOW_SHORTS and not is_range:
                return False
            if bool(getattr(settings, "ENABLE_ORDERBOOK_ENGINE", False)) and bool(getattr(settings, "OB_GATE_ENTRIES", True)):
                ob_snap = ORDERBOOK_STORE.snapshot(symbol)
                if ob_snap and ob_snap.get("age_sec", 1e9) > float(getattr(settings, "OB_DATA_MAX_AGE_SEC", 15.0)):
                    ob_snap = None
                ob_sig = OrderBookAnalyzer.analyze(ob_snap, levels=int(getattr(settings, "OB_DEPTH_LEVELS", 10)))
                _is_position = str(result.regime or "").lower() not in ("range", "scalp")
                _max_spread = float(getattr(settings, "OB_POSITION_MAX_SPREAD_PCT" if _is_position else "OB_MAX_SPREAD_PCT", 0.20 if _is_position else 0.08))
                # (#depth-profiles-2026-07-27) Тот же профиль, что и в основном
                # пути входа — иначе пред-проход и публикация разойдутся в
                # оценке одного и того же сетапа.
                from services.depth_profiles import depth_gate_params

                _dp = depth_gate_params(getattr(result, "regime", None))
                _dp["max_spread_pct"] = _max_spread
                ob_ok, _ = OrderBookAnalyzer.entry_gate(
                    result.action, ob_sig,
                    **{k: v for k, v in _dp.items() if k != "profile"},
                )
                if not ob_ok:
                    return False
                # LiquidityGuard: адаптивный спред-блок (свип-риск тонкой ликвидности).
                try:
                    from services.liquidity_guard import LIQUIDITY_GUARD
                    _sp_bps = (ob_sig.spread_pct * 100.0) if ob_sig and ob_sig.spread_pct is not None else None
                    if LIQUIDITY_GUARD.entry_blocked(symbol, sp_bps=_sp_bps)[0]:
                        return False
                except Exception:
                    pass
            entry_from = float(result.entry_zone[0]); entry_to = float(result.entry_zone[1])
            entry_mid = (entry_from + entry_to) / 2.0
            try:
                entry_price = float(self.trade_plan_builder.htx.price_to_precision(symbol, entry_mid))
            except Exception:
                entry_price = entry_mid
            stop = float(result.stop_price); tp1 = float(result.tp["tp1"]); tp2 = float(result.tp["tp2"])
            # (#target-geometry-2026-12-04) тот же гейт, что в основном пути:
            # иначе пред-проход делит бюджет на кандидатов, которых публикация отвергнет
            from services import target_geometry as _tg

            stop = float(_tg.finalize_stop(
                side=result.action, entry=entry_price, stop=stop, tp1=tp1,
                regime=str(result.regime or ""),
                round_fn=lambda _p: self._round_price(symbol, _p),
            )["stop"])
            _geo = _tg.evaluate(side=result.action, entry=entry_price, stop=stop,
                                tp1=tp1, tp2=tp2, regime=str(result.regime or ""))
            if _geo is not None and _geo.get("blocks"):
                return False
            plan = self.trade_plan_builder.build_plan(
                symbol=symbol, side=result.action, entry_price=entry_price,
                stop_price=stop, tp1=tp1, tp2=tp2, balance_usdt=balance_usdt, scalp=is_range,
            )
            if not plan.is_valid:
                return False
            if not is_range:
                sq = result.setup_quality if isinstance(result.setup_quality, dict) else {}
                eff = self._intelligence_effective_confidence(result)
                grade = self.quality.grade(
                    confidence=result.confidence_hint, rationale=f"intelligence_{result.reason}",
                    regime=result.regime, setup_score=sq.get("final_score"), effective_confidence=eff,
                )
                if not self.quality.should_publish_to_clients(
                    grade=grade, setup_score=sq.get("final_score"), effective_confidence=eff,
                    setup_decision=result.setup_decision, setup_quality=sq,
                ):
                    return False
                pd = self.production_gate.check(
                    grade=grade, setup_score=sq.get("final_score"), effective_confidence=eff,
                    net_rr_tp1=plan.net_rr_tp1, net_rr_tp2=plan.net_rr_tp2, priority_score=100.0,
                )
                if not pd.allowed:
                    return False
            return True
        except Exception:
            return False

    def _compute_dynamic_budget(self, db, bot, balance_usdt):
        """Пред-проход: кэшируем анализ символов, считаем готовых кандидатов и
        делим свободную маржу. Возвращает (budget_usdt|None, analyses_cache, ready, free)."""
        analyses: dict = {}
        ready = 0
        for symbol in bot.config_json.get("symbols", []):
            try:
                result = self.intelligence.analyze_symbol(symbol)
            except Exception:
                result = None
            analyses[symbol] = result
            if result is not None and self._ready_candidate_check(db, bot, symbol, result, balance_usdt):
                ready += 1
        try:
            from services.live_executor import LIVE_EXECUTOR
            equity = LIVE_EXECUTOR.effective_equity_usdt()
        except Exception:
            equity = float(getattr(settings, "RISK_EQUITY_USDT", balance_usdt))
        # (#capital-envelopes-2026-08-21) Потолок направленных — их КОНВЕРТ, а не
        # доля «всего эквити». Раньше 70% брались от полного депозита, при том что
        # арбитраж и сетка независимо претендовали ещё на ~47%: сумма обещаний
        # превышала капитал. Конверт же отдаёт направленным долю выключенных и
        # ПУСТЫХ контуров, поэтому при GRID_ENABLED=false и ENABLE_FUNDING_ARB=false
        # они получают все 95%, а не сидят на 70% при простаивающих деньгах.
        try:
            from services import capital_envelopes as envelopes

            used_pct = envelopes.envelope_pct(envelopes.DIRECTIONAL, db=db)
        except Exception:  # noqa: BLE001 — учёт капитала не должен ронять цикл
            used_pct = float(getattr(settings, "ANTI_DRAIN_POSITION_MAX_USED_MARGIN_PCT", 70.0))
        ceiling = equity * used_pct / 100.0
        try:
            used = float(self.exposure_guard.used_margin(db, bot.id) or 0.0)
        except Exception:
            used = 0.0
        free = max(0.0, ceiling - used)
        from services.margin_allocator import per_trade_margin
        cap = float(getattr(settings, "DYNAMIC_MARGIN_CAP_PCT_OF_FREE", 1.0))
        # (#fair-share-2026-07-27) Равная доля каждому символу вселенной вместо
        # «первый готовый забирает всё»: иначе сетапы отклоняются не по качеству,
        # а потому что деньги уже занял другой символ.
        universe = 0
        if bool(getattr(settings, "DYNAMIC_MARGIN_FAIR_SHARE", True)):
            universe = len(bot.config_json.get("symbols", []) or [])
        budget = (
            per_trade_margin(free, ready, cap_pct_of_free=cap,
                             universe_size=universe, ceiling=ceiling)
            if ready > 0 else None
        )
        return budget, analyses, ready, free

    async def _publish_new_signal_safely(
        self,
        *,
        db: Session,
        sig: Signal,
        signal_payload: dict,
        effective_confidence: float,
        grade: str,
        is_public: bool,
        result=None,
    ) -> bool:
        """
        Publish Telegram notification without rolling back the trading state.

        In paper mode Telegram delivery is operationally important, but it must not
        erase a valid published signal: otherwise the lifecycle never gets a
        chance to open a paper position or write ML outcomes. In live modes we
        still keep the DB transaction safe and mark the signal as telegram_failed.
        """
        try:
            await self.telegram_router.publish_new_signal(
                signal=signal_payload,
                confidence=effective_confidence,
                grade=grade,
                signal_id=sig.id,
                is_public=is_public,
            )
            return True

        except Exception as telegram_error:
            error_text = f"{type(telegram_error).__name__}: {repr(telegram_error)}"
            live_delivery_required = bool(getattr(settings, "is_live_enabled", False)) or str(
                getattr(settings, "TRADING_MODE", "paper_signal")
            ).lower().startswith("live")
            vip_delivery_required = bool(is_public)
            # In paper modes Telegram is delivery/SLA telemetry, not a trading-state
            # gate. Keep public paper signals active so the lifecycle can open and
            # close paper positions while Telegram retry worker restores delivery.
            delivery_required = live_delivery_required

            plan_json = sig.plan_json or {}
            plan_json["telegram_delivery"] = {
                "ok": False,
                "error": error_text,
                "mode": "required_live" if delivery_required else "non_blocking_paper",
                "vip_delivery_required": vip_delivery_required,
                "live_delivery_required": live_delivery_required,
            }
            sig.plan_json = plan_json

            if delivery_required:
                sig.status = "telegram_failed"
                sig.closed_reason = "initial_vip_telegram_publish_failed" if vip_delivery_required else "initial_telegram_publish_failed"
                event_status = "telegram_failed"
                event_decision = sig.closed_reason
            else:
                # Paper diagnostics and public paper signals continue even if
                # Telegram delivery fails; delivery retry/SLA is tracked separately.
                event_status = "warning"
                event_decision = "telegram_delivery_failed_signal_kept_published"

            db.add(
                IntelligenceEvent(
                    symbol=sig.symbol,
                    status=event_status,
                    decision=event_decision,
                    action=sig.side,
                    regime=getattr(result, "regime", None),
                    radar_state=getattr(result, "radar_state", None),
                    confidence_hint=getattr(result, "confidence_hint", None),
                    setup_score=(getattr(result, "setup_quality", {}) or {}).get("final_score", 0.0)
                    if result is not None
                    else None,
                    payload_json={
                        "signal_id": sig.id,
                        "symbol": sig.symbol,
                        "side": sig.side,
                        "grade": grade,
                        "is_public": is_public,
                        "telegram_error": error_text,
                        "delivery_required": delivery_required,
                        "vip_delivery_required": vip_delivery_required,
                        "live_delivery_required": live_delivery_required,
                    },
                )
            )
            db.flush()
            return False

    def _intelligence_effective_confidence(self, result, details: dict | None = None) -> float:
        """
        Калибрует confidence для Intelligence-сигналов перед grade/publish.

        Этапы калибровки:
        1. Base = confidence_hint из MarketIntelligenceEngine
        2. Setup quality adjustment — см. services/confidence_scale.calibrate.
           Формула жила здесь в третьей копии и расходилась со сканом: тут не
           было ветки approve≥62 и множитель был 0.90 против 0.92. Владелец
           смотрел на скан, робот торговал по другому числу.
        3. MLScorer v2 adjustment — выравнивает через multi-factor features
        """

        _calibration = confidence_calibration(result)
        calibrated = _calibration.effective
        if details is not None:
            details.update(_calibration.as_dict())

        # ── MLScorer v2 secondary calibration ────────────────────────────────
        # Extract features from the primary signal timeframe (15m preferred, else 5m).
        try:
            timeframes = result.timeframes if isinstance(result.timeframes, dict) else {}
            tf_ctx = timeframes.get("15m") or timeframes.get("5m") or {}
            if isinstance(tf_ctx, dict) and tf_ctx:
                ml_features = {
                    "last_close":   tf_ctx.get("last_close", 0),
                    "ema20":        tf_ctx.get("ema20", 0),
                    "ema50":        tf_ctx.get("ema50", 0),
                    "volume":       tf_ctx.get("volume", 0),
                    "volume_ma":    tf_ctx.get("volume_ma20", 1) or 1,
                    "rsi":          tf_ctx.get("rsi14", 50.0),
                    "macd_hist":    tf_ctx.get("macd_hist", 0),
                    "macd_hist_prev": 0.0,  # not stored in ctx; neutral
                }
                grade_stats = self._get_grade_stats()
                ml_result = self.ml.score(
                    ml_features,
                    regime=result.regime,
                    grade=getattr(result, "grade", None),
                    grade_stats=grade_stats,
                )
                ml_confidence = ml_result.confidence  # [35, 95]

                # Blend: 70% calibrated (from intelligence) + 30% MLScorer
                #
                # (#ml-blend-visible-2026-09-06) Шаг записывается в план. На
                # #475 карточка показывала 71.7 в диагностике и 60.67 в шапке —
                # два разных числа под одним словом «уверенность», и различить
                # их было нечем: 71.7 это ДО смешивания, 60.67 после
                # (71.7×0.7 + 35×0.3).
                #
                # (#ml-blend-contract-2026-09-07) Раньше режима здесь не было
                # вовсе: смешивание шло при любом ML_MODE, включая off. А
                # уверенность гейтит вход и задаёт грейд — то есть контракт
                # «shadow считает и логирует, на сделки НЕ влияет» нарушался
                # молча. Цена вопроса измерена: у #479 уверенность после этого
                # шага составила 60.02 при пороге 60.0, то есть шаг решал, быть
                # сделке или нет; у #476 он опустил 75.8 до 63.5 и сменил грейд
                # с A на B.
                #
                # Теперь вмешательство только в full_auto — там, где по
                # контроллеру ML и так гейтит и масштабирует. Считаем и
                # записываем при этом ВСЕГДА: это и есть shadow, и без записи
                # нельзя будет сравнить, что смешивание сделало бы.
                #
                # Режим спрашиваем ЭФФЕКТИВНЫЙ: контроллер понижает full_auto до
                # shadow при слабом или протухшем AUC, и обойти это понижение
                # значило бы вернуть дыру с другой стороны.
                ml_mode = self.ml_controller.effective_mode()
                applied = ml_mode == "full_auto"
                before_ml = calibrated
                blended = round(min(calibrated * 0.70 + ml_confidence * 0.30, 92.0), 2)
                if applied:
                    calibrated = blended
                if details is not None:
                    details["ml_blend"] = {
                        "before_ml": round(before_ml, 2),
                        "ml_confidence": round(float(ml_confidence), 2),
                        "weight": 0.30,
                        "after_ml": blended,
                        "applied": applied,
                        "ml_mode": ml_mode,
                    }
        except Exception:
            pass  # MLScorer errors must never block signal generation

        return calibrated

    def _get_grade_stats(self) -> dict | None:
        """Return cached grade stats, refreshing every N loop iterations."""
        self._grade_stats_loop_counter += 1
        if (
            self._grade_stats_cache is None
            or self._grade_stats_loop_counter >= self._GRADE_STATS_REFRESH_EVERY
        ):
            try:
                self._grade_stats_cache = self.ml_outcome_stats.grade_stats(min_count=3)
                self._grade_stats_loop_counter = 0
            except Exception:
                pass  # stale cache is fine; never block the loop
        return self._grade_stats_cache

    def _should_record_block_event(self, db: Session, symbol: str, decision: str) -> bool:
        """(#audit-event-spam) Дедуп повторяющихся blocked-событий: одно и то же
        (symbol, decision) не пишем чаще INTEL_EVENT_DEDUP_MINUTES. До фикса
        blocked_post_loss_cooldown/blocked_depth_gate писались каждый тик (~70с)
        весь период блокировки — 34.7k строк в intelligence_events."""
        minutes = float(getattr(settings, "INTEL_EVENT_DEDUP_MINUTES", 10.0))
        if minutes <= 0:
            return True
        since = datetime.now(timezone.utc) - timedelta(minutes=minutes)
        recent = (
            db.query(IntelligenceEvent.id)
            .filter(
                IntelligenceEvent.symbol == symbol,
                IntelligenceEvent.decision == decision,
                IntelligenceEvent.created_at >= since,
            )
            .first()
        )
        return recent is None

    def _should_send_short_block_alert(self, db: Session, symbol: str) -> bool:
        minutes = getattr(settings, "SHORT_ALERT_THROTTLE_MINUTES", 60)
        since = datetime.now(timezone.utc) - timedelta(minutes=minutes)

        recent = (
            db.query(IntelligenceEvent)
            .filter(
                IntelligenceEvent.symbol == symbol,
                IntelligenceEvent.status == "blocked",
                IntelligenceEvent.decision == "robot_short_candidate_alert_sent",
                IntelligenceEvent.created_at >= since,
            )
            .first()
        )

        return recent is None

    def _should_send_plan_reject_alert(self, db: Session, symbol: str, reject_reason: str) -> bool:
        minutes = int(getattr(settings, "PLAN_REJECT_ALERT_THROTTLE_MINUTES", 30))
        return self._no_recent_reject_event(db, symbol, reject_reason, minutes)

    def _should_record_reject_event(self, db: Session, symbol: str, reject_reason: str) -> bool:
        """(#reject-event-dedup-2026-07-21) Событие rejected пишем не чаще раза в
        окно — иначе один застрявший кандидат заливает ленту (и хоронит полезные
        события) часами. Окно короче алертового: событие периодически
        подтверждает, что условие ещё живо."""
        minutes = int(getattr(settings, "REJECT_EVENT_THROTTLE_MINUTES", 15))
        return self._no_recent_reject_event(db, symbol, reject_reason, minutes)

    def _no_recent_reject_event(self, db: Session, symbol: str, reject_reason: str, minutes: int) -> bool:
        since = datetime.now(timezone.utc) - timedelta(minutes=minutes)

        recent = (
            db.query(IntelligenceEvent)
            .filter(
                IntelligenceEvent.symbol == symbol,
                IntelligenceEvent.status == "rejected",
                IntelligenceEvent.decision == reject_reason,
                IntelligenceEvent.created_at >= since,
            )
            .first()
        )

        return recent is None
