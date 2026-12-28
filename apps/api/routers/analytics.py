from datetime import datetime, timezone
from fastapi import APIRouter, Depends, HTTPException
from core.config import settings
from core.db import SessionLocal
from core.security import require_owner_action
from services.close_reasons import reached_tp2
from models.bot import Bot
from models.signal import Signal
from services.exposure_guard import ExposureGuard
from services.phantom_fill import phantom_adjustment, summarize as summarize_phantom
from services.ttl_cache import ttl_cache
from services.validation_gates import ValidationGateService
from services.outcome_diagnostics import OutcomeDiagnosticsService
from services.symbol_performance_summary import SymbolPerformanceSummaryService
from services.symbol_policy_replay import SymbolPolicyReplayService
from services.daily_quality_report import DailyQualityReportService

router = APIRouter(prefix="/analytics", tags=["analytics"])


def _analytics_summary_data():
    """
    Core analytics computation. Callable both as a route handler and
    as an internal helper (e.g. from system readiness endpoint).
    Creates and closes its own DB session.
    """
    db = SessionLocal()
    try:
        total = db.query(Signal).count()

        closed_signals = db.query(Signal).filter(Signal.status == "closed").all()
        active_statuses = ["published", "opened", "tp1", "breakeven"]
        active_signals = db.query(Signal).filter(Signal.status.in_(active_statuses)).all()

        expired = db.query(Signal).filter(Signal.status == "expired").count()
        rejected = db.query(Signal).filter(Signal.status == "rejected").count()
        telegram_failed = db.query(Signal).filter(Signal.status == "telegram_failed").count()
        queued = db.query(Signal).filter(Signal.status == "queued").count()

        wins = losses = 0
        wins_honest = losses_honest = 0
        total_result_pct = total_net_pnl = total_costs = 0.0
        closed_with_money = 0

        for s in closed_signals:
            result_pct = float(s.result_pct or 0)
            total_result_pct += result_pct
            net_pnl = s.closed_net_pnl
            if net_pnl is not None:
                net_pnl = float(net_pnl)
                total_net_pnl += net_pnl
                closed_with_money += 1
                wins += 1 if net_pnl > 0 else 0
                losses += 1 if net_pnl <= 0 else 0
                # (#analytics-honest-winrate-2026-07-27) Победа тоже должна быть
                # честной. Раньше winrate считался от сырого closed_net_pnl —
                # сделка, «закрытая» по цене выше собственного максимума, попадала
                # в победы, и карточка winrate противоречила карточке PnL рядом.
                _, adj = phantom_adjustment(s)
                honest_pnl = net_pnl + adj
                wins_honest += 1 if honest_pnl > 0 else 0
                losses_honest += 1 if honest_pnl <= 0 else 0
            else:
                wins += 1 if result_pct > 0 else 0
                losses += 1 if result_pct <= 0 else 0
                wins_honest += 1 if result_pct > 0 else 0
                losses_honest += 1 if result_pct <= 0 else 0
            if s.closed_total_cost is not None:
                total_costs += float(s.closed_total_cost)

        closed_count = len(closed_signals)
        winrate = round((wins / closed_count * 100), 2) if closed_count else 0.0
        winrate_honest = round((wins_honest / closed_count * 100), 2) if closed_count else 0.0
        avg_net_pnl = round((total_net_pnl / closed_with_money), 6) if closed_with_money else 0.0

        # (#phantom-fill-2026-07-25) Сводка питалась ТОЛЬКО от closed_net_pnl, а он
        # завышен фантомными филлами — главная карточка дашборда показывала прибыль
        # по ценам, которых рынок не видел. Отдаём обе цифры: сырую (для сверки с
        # историей) и честную (для решений).
        phantom = summarize_phantom(closed_signals)
        total_net_pnl_honest = round(total_net_pnl + phantom["phantom_fill_delta_usdt"], 6)
        avg_net_pnl_honest = (
            round(total_net_pnl_honest / closed_with_money, 6) if closed_with_money else 0.0
        )

        guard = ExposureGuard()
        bot = db.query(Bot).filter(Bot.name == "Main Robot").first()
        used_margin = max_allowed_margin = free_margin = 0.0

        if bot:
            equity_usdt = float(getattr(settings, "RISK_EQUITY_USDT", 950.0))
            max_used_margin_pct = float(getattr(settings, "MAX_USED_MARGIN_PCT", 0.85))
            used_margin = guard.used_margin(db, bot.id)
            max_allowed_margin = round(equity_usdt * max_used_margin_pct, 6)
            free_margin = round(max_allowed_margin - used_margin, 6)

        return {
            "total_signals": total,
            "active_signals": len(active_signals),
            "closed_signals": closed_count,
            "expired_signals": expired,
            "rejected_signals": rejected,
            "telegram_failed_signals": telegram_failed,
            "queued_signals": queued,
            "wins": wins,
            "losses": losses,
            "winrate": winrate,
            "wins_honest": wins_honest,
            "losses_honest": losses_honest,
            "winrate_honest": winrate_honest,
            "total_result_pct": round(total_result_pct, 4),
            "total_net_pnl_usdt": round(total_net_pnl, 6),
            "total_net_pnl_honest_usdt": total_net_pnl_honest,
            "avg_net_pnl_usdt": avg_net_pnl,
            "avg_net_pnl_honest_usdt": avg_net_pnl_honest,
            "total_costs_usdt": round(total_costs, 6),
            **{k: v for k, v in phantom.items() if k != "phantom_fill_delta_usdt"},
            "exposure": {
                "used_margin": used_margin,
                "max_allowed_margin": max_allowed_margin,
                "free_margin": free_margin,
                "active_signals_count": len(active_signals),
            },
        }
    finally:
        db.close()


@router.get("/summary", dependencies=[Depends(require_owner_action)])
def analytics_summary():
    # (#ui-speed-2026-12-05) 11.7 с на каждый запрос главной/журнала; данные —
    # вся история закрытых, за 30 с меняются на одну-две сделки
    return _analytics_summary_cached()


@ttl_cache(30.0)
def _analytics_summary_cached():
    return _analytics_summary_data()


@router.get("/validation-gates", dependencies=[Depends(require_owner_action)])
def analytics_validation_gates(limit: int | None = None):
    db = SessionLocal()
    try:
        return ValidationGateService().evaluate(db, limit=limit)
    finally:
        db.close()


@router.get("/reason-breakdown", dependencies=[Depends(require_owner_action)])
def analytics_reason_breakdown(limit: int = 500):
    db = SessionLocal()
    try:
        limit = min(max(limit, 50), 5000)
        signals = (
            db.query(Signal)
            .filter(Signal.status == "closed")
            .order_by(Signal.id.desc())
            .limit(limit)
            .all()
        )
        rows: dict = {}
        total_net = 0.0
        total_count = len(signals)

        for s in signals:
            reason = str(s.closed_reason or "unknown")
            result_pct = float(s.result_pct or 0.0)
            net = float(s.closed_net_pnl or 0.0)
            cost = float(s.closed_total_cost or 0.0)
            total_net += net
            if reason not in rows:
                rows[reason] = {"reason": reason, "count": 0, "wins": 0, "losses": 0,
                                "sum_result_pct": 0.0, "sum_net_pnl_usdt": 0.0, "sum_costs_usdt": 0.0}
            row = rows[reason]
            row["count"] += 1
            row["sum_result_pct"] += result_pct
            row["sum_net_pnl_usdt"] += net
            row["sum_costs_usdt"] += cost
            if net > 0:
                row["wins"] += 1
            else:
                row["losses"] += 1

        items = []
        for reason, row in rows.items():
            count = row["count"] or 1
            share = round((row["count"] / total_count) * 100, 2) if total_count else 0.0
            avg_net = row["sum_net_pnl_usdt"] / count
            avg_result = row["sum_result_pct"] / count
            pnl_share = round((row["sum_net_pnl_usdt"] / total_net) * 100, 2) if total_net else 0.0
            items.append({
                "reason": reason, "count": row["count"], "share_pct": share,
                "wins": row["wins"], "losses": row["losses"],
                "avg_result_pct": round(avg_result, 4),
                "sum_net_pnl_usdt": round(row["sum_net_pnl_usdt"], 6),
                "avg_net_pnl_usdt": round(avg_net, 6),
                "sum_costs_usdt": round(row["sum_costs_usdt"], 6),
                "pnl_share_pct": pnl_share,
            })
        items.sort(key=lambda x: (x["sum_net_pnl_usdt"], -x["count"]))
        return {"status": "ok", "sample_closed_signals": total_count,
                "total_net_pnl_usdt": round(total_net, 6), "items": items}
    finally:
        db.close()


@router.get("/outcome-root-cause", dependencies=[Depends(require_owner_action)])
def analytics_outcome_root_cause(reason: str = "failed_setup_exit", limit: int = 500):
    return _outcome_root_cause_cached(reason, int(limit))


@ttl_cache(120.0)
def _outcome_root_cause_cached(reason: str, limit: int):
    db = SessionLocal()
    try:
        return OutcomeDiagnosticsService().root_cause(db, reason=reason, limit=limit)
    finally:
        db.close()


@router.get("/regime-expectancy", dependencies=[Depends(require_owner_action)])
def analytics_regime_expectancy(window_hours: float = 720.0, max_rows: int = 4000):
    """(#regime-expectancy-report-2026-09-04) Что режим РЕАЛЬНО даёт против
    того, что требует гейт входа.

    04.09 система сутки не открыла ни одной сделки, главный блокер —
    `tp2_reached_too_rarely`. Гейт требует долю достижений TP2 не ниже
    1/(1+RR), то есть безубыточную частоту для ставки «всё или ничего». Но мы
    так не торгуем: на TP1 фиксируется половина, после TP1 стоп в безубытке,
    защитные выходы банкуют часть хода.

    Здесь эти две величины стоят рядом, чтобы решать по факту, а не по
    предположению, какой из конъюнктивных гейтов виноват.
    """
    from services.regime_expectancy_report import build

    db = SessionLocal()
    try:
        return build(db, window_hours=window_hours, max_rows=max_rows)
    finally:
        db.close()


@router.get("/stop-forensics", dependencies=[Depends(require_owner_action)])
def analytics_stop_forensics(window_hours: float = 720.0, regime: str | None = None,
                             side: str | None = None, max_rows: int = 4000,
                             outcome: str = "stop"):
    """(#stop-forensics-2026-09-04) Чем сделка, дошедшая до стопа, отличалась
    НА ВХОДЕ от остальных.

    Замер 04.09: 37 стопов дали −53.82 USDT, остальные 54 сделки +34.16. Без
    стопов система прибыльна — весь минус в одном ведре, и сопровождение тут
    ни при чём (tz_kama режет в среднем по −0.38, breakeven_stop вообще в
    плюс). Значит вопрос к отбору входов.

    Сравнивает распределения признаков входа между двумя группами. Ничего не
    блокирует и ничего не меняет — только показания.

    `side=short` / `side=long` — разбивка по стороне сделки. Нужна потому, что
    structure_score построен по шкале «хорошо для лонга» и для шортов не
    зеркалится ни в confidence, ни в setup_quality: если асимметрия реальна,
    у шортов setup_quality.structure_quality разделяет группы, а у лонгов нет.

    `outcome=tp1` (#tp1-forensics-2026-09-11) — те же признаки входа, но группы
    делятся по достижению TP1. Проверка перед гейтом на TP1: отбирает ли хоть
    что-то на входе сделки, дошедшие до TP1, или гейт стал бы выключателем
    торговли, как гейт по TP2.
    """
    from services.stop_loss_forensics import _OUTCOMES, build

    if outcome not in _OUTCOMES:
        raise HTTPException(status_code=400,
                            detail=f"outcome must be one of {sorted(_OUTCOMES)}")
    db = SessionLocal()
    try:
        return build(db, window_hours=window_hours, regime=regime, side=side,
                     max_rows=max_rows, outcome=outcome)
    finally:
        db.close()


@router.get("/stop-width", dependencies=[Depends(require_owner_action)])
def analytics_stop_width(window_hours: float = 2160.0, trade_mode: str | None = None,
                         side: str | None = None, max_rows: int = 4000):
    """(#stop-width-2026-09-12) Не слишком ли далеко стоит стоп.

    Гейт на TP1 не прошёл проверку: лучшая когорта доходит до TP1 в 38% и всё
    равно в минусе — стоп стоит дальше цели. Здесь каждая сделка проигрывается
    по своей траектории со стопом на доле k нынешней дистанции (первое событие
    до TP1 решает). Ничего не меняет — только показания.
    """
    from services.stop_width_curve import build

    db = SessionLocal()
    try:
        return build(db, window_hours=window_hours, trade_mode=trade_mode,
                     side=side, max_rows=max_rows)
    finally:
        db.close()


@router.get("/market-paths", dependencies=[Depends(require_owner_action)])
def analytics_market_paths():
    """(#market-path-2026-12-04) Сколько траекторий по свечам собрано для гейта
    достижимости — по движкам, с ошибками сбора."""
    from collections import Counter
    from datetime import datetime, timedelta, timezone

    from core.config import settings
    from models.signal import Signal
    from services.market_path import PATH_VERSION, _engine, usable_path

    db = SessionLocal()
    try:
        cutoff = datetime.now(timezone.utc) - timedelta(days=float(settings.ML_TRAIN_WINDOW_DAYS))
        complete, incomplete, missing, errors = Counter(), Counter(), Counter(), Counter()
        for s in db.query(Signal).filter(Signal.status == "closed", Signal.closed_at >= cutoff).all():
            plan = s.plan_json if isinstance(s.plan_json, dict) else {}
            eng = _engine(str(plan.get("regime") or ""))
            mp = plan.get("market_path") if isinstance(plan.get("market_path"), dict) else None
            if mp is None:
                missing[eng] += 1
            elif usable_path(plan, s.side):
                complete[eng] += 1
            else:
                # (#market-path-initial-stop-2026-12-10) прежняя версия или стоп
                # на стороне прибыли — в замеры не идёт, дособирается заново
                incomplete[eng] += 1
                if mp.get("v") != PATH_VERSION:
                    errors[f"stale_v{mp.get('v')}"] += 1
                elif mp.get("complete"):
                    errors["stop_not_on_loss_side"] += 1
                else:
                    errors[str(mp.get("error") or "unknown")] += 1
        return {"window_days": float(settings.ML_TRAIN_WINDOW_DAYS),
                "min_sample": int(settings.TP_REACH_MIN_SAMPLE),
                "path_version": PATH_VERSION,
                "complete": dict(complete), "incomplete": dict(incomplete),
                "not_collected_yet": dict(missing), "errors": dict(errors)}
    finally:
        db.close()


@router.get("/stop-width-market", dependencies=[Depends(require_owner_action)])
def analytics_stop_width_market(engine: str = "trend"):
    """(#stop-width-market-2026-12-05) Стоп уже исходного — на ходе цены по
    свечам, а не на наших траекториях (их обрывают наши же выходы).

    by_k: стоп k × исходный, TP1/TP2 на тех же ценах, результат в R нового
    риска по половинам. stop_capped_to_tp1: стоп не шире TP1 (цель ≥ 1R) —
    отдельно на сделках, где TP1 был ближе стопа. Ничего не меняет.
    """
    from services.market_path import stop_width_report

    db = SessionLocal()
    try:
        return stop_width_report(db, engine=engine)
    finally:
        db.close()


@router.get("/breadth", dependencies=[Depends(require_owner_action)])
def analytics_breadth(engine: str = "trend", window_min: float = 30.0):
    """(#breadth-2026-12-05) Результат входа по ширине рынка: сколько других
    символов система хотела торговать в ту же сторону за окно до входа."""
    from services.market_path import breadth_report

    db = SessionLocal()
    try:
        return breadth_report(db, engine=engine, window_min=min(max(window_min, 5.0), 240.0))
    finally:
        db.close()


@router.get("/ladder-variants", dependencies=[Depends(require_owner_action)])
def analytics_ladder_variants(engine: str = "trend"):
    """(#ladder-variants-2026-12-05) Текущая лестница против «дать прибыли
    бежать» (трейл за пиком без TP2) на тех же траекториях, по половинам."""
    from services.market_path import ladder_variants_report

    db = SessionLocal()
    try:
        return ladder_variants_report(db, engine=engine)
    finally:
        db.close()


@router.get("/blocked-outcomes", dependencies=[Depends(require_owner_action)])
def analytics_blocked_outcomes(hours: float = 48.0, box_pct: float = 1.2, horizon_h: float = 24.0):
    """(#blocked-outcomes-2026-12-05) Что стало бы с кандидатами, которых отсекли
    гейты: по рынку от события, ±box_pct, по отказам × сторонам × 6 ч. Ничего не меняет."""
    from services.market_path import blocked_outcomes

    db = SessionLocal()
    try:
        return blocked_outcomes(db, hours=min(max(hours, 1.0), 120.0), box_pct=max(box_pct, 0.1),
                                horizon_h=min(max(horizon_h, 1.0), 48.0))
    finally:
        db.close()


@router.get("/geometry-vol", dependencies=[Depends(require_owner_action)])
def analytics_geometry_vol(days: float = 45.0, horizon_h: float = 24.0):
    """(#geometry-vol-2026-12-05) Кандидаты target_below_stop по ширине стопа:
    R при цели TP1 плана / 1R / 2R, по половинам окна. Ничего не меняет."""
    from services.market_path import geometry_vol_report

    db = SessionLocal()
    try:
        return geometry_vol_report(db, days=min(max(days, 1.0), 90.0),
                                   horizon_h=min(max(horizon_h, 1.0), 48.0))
    finally:
        db.close()


@router.get("/vol-trend-test", dependencies=[Depends(require_owner_action)])
def analytics_vol_trend_test(days: float = 1300.0, refresh: bool = False):
    """(#vol-trend-test-2026-12-05) Продолжение тренда после всплеска
    волатильности на многолетних часовиках: заранее заданное правило, контроль
    при обычной волатильности, половины/годы/символы/эпизоды, соседние
    параметры для устойчивости. Считается в фоне; повторяй запрос, пока
    status=computing. Ничего не включает."""
    from services import vol_trend_test

    return vol_trend_test.start_or_get(days=min(max(days, 120.0), 2000.0), refresh=refresh)


@router.get("/vol-fade-test", dependencies=[Depends(require_owner_action)])
def analytics_vol_fade_test(days: float = 1300.0, refresh: bool = False):
    """(#vol-fade-test-2026-12-05) Обратная сделка на том же триггере всплеска:
    против движения, стоп 2 ATR, цели 1/2/3R и выход по времени 24/72 ч;
    контроль при обычной волатильности. В фоне, повторяй до status=done.
    Ничего не включает."""
    from services import vol_trend_test

    return vol_trend_test.start_or_get(days=min(max(days, 120.0), 2000.0), refresh=refresh,
                                       mode="fade")


@router.get("/engine-diagnosis", dependencies=[Depends(require_owner_action)])
def analytics_engine_diagnosis(engine: str = "scalp"):
    """(#engine-diagnosis-2026-12-05) Где движок теряет R: журнал (факт,
    издержки, брутто), направление, текущая лестница брутто/нетто, сетка
    выходов walk-forward по половинам. Ничего не меняет."""
    from services.market_path import engine_diagnosis_report

    db = SessionLocal()
    try:
        return engine_diagnosis_report(db, engine=engine)
    finally:
        db.close()


@router.get("/htf-trend-test", dependencies=[Depends(require_owner_action)])
def analytics_htf_trend_test(days: float = 3000.0, refresh: bool = False, mode: str = "systems"):
    """(#htf-trend-test-2026-12-07) Тренд на старших таймфреймах: пробой
    канала Дончиана (1d) и пересечение EMA (4h) — правило задано заранее,
    стоп 2 ATR, выход по каналу/пересечению или трейл 3 ATR, издержки и funding;
    контроль — случайный вход той же стороны. В фоне; повторяй до status=done.
    Ничего не включает.

    mode=trades (#htf-trade-alignment-2026-12-10): сделки самого робота против
    старшего режима на момент сигнала — дневной Дончиан 20/10 (основной),
    справочно середина 20-дневного канала и EMA20/100 на 4h; вердикт по
    правилу, записанному в services/htf_trend_test.py до замера."""
    from services import htf_trend_test

    if str(mode).lower() == "trades":
        return htf_trend_test.trades_start_or_get(refresh=refresh)
    return htf_trend_test.start_or_get(days=min(max(days, 365.0), 4000.0), refresh=refresh)


@router.get("/donchian-portfolio", dependencies=[Depends(require_owner_action)])
def analytics_donchian_portfolio(days: float = 3000.0, refresh: bool = False):
    """(#donchian-portfolio-2026-12-07) Портфельная симуляция Дончиана 20/10 на
    дневках: один счёт, все символы, риск на сделку 0.25–2 %, лимит риска на
    направление, плечо до 10, издержки и funding. CAGR, просадка, годы,
    половины. В фоне; опрашивать без refresh. Ничего не включает."""
    from services import donchian_portfolio

    return donchian_portfolio.start_or_get(days=min(max(days, 365.0), 4000.0), refresh=refresh)


@router.get("/donchian-filters", dependencies=[Depends(require_owner_action)])
def analytics_donchian_filters(days: float = 3000.0, refresh: bool = False):
    """(#donchian-filters-2026-12-07) Фильтры боковика для Дончиана 20/10
    (SMA200, ADX≥20, объём выше среднего): отсечённые сделки против
    оставленных по половинам и портфель с фильтром против без. В фоне;
    опрашивать без refresh. Ничего не включает."""
    from services import donchian_filters

    return donchian_filters.start_or_get(days=min(max(days, 365.0), 4000.0), refresh=refresh)

@router.get("/donchian-universe", dependencies=[Depends(require_owner_action)])
def analytics_donchian_universe(days: float = 3000.0, refresh: bool = False):
    """(#donchian-universe-2026-12-08) Дончиан 20/10 на 20 символах вне
    исходных 15 (DONCHIAN_EXTRA_SYMBOLS): правило − контроль по половинам,
    доля символов в плюсе, соседи; вердикт accept/reject/insufficient по
    правилу, заданному заранее. В фоне; опрашивать без refresh. Ничего не
    включает."""
    from services import donchian_universe

    return donchian_universe.start_or_get(days=min(max(days, 365.0), 4000.0), refresh=refresh)


@router.get("/donchian-tf-test", dependencies=[Depends(require_owner_action)])
def analytics_donchian_tf_test(tf: str = "1d", refresh: bool = False, compact: bool = False):
    """(#donchian-universal-2026-12-10) Дончиан 20/10 на таймфрейме tf (1w, 1d,
    4h, 1h, 15m, 5m) с вариантами из таблицы владельца: вердикт по правилу
    donchian_universe отдельно на группу base/ext и вариант. Вердикт пишется
    в книгу таймфрейма — по нему решается, какие ячейки могут идти в live.
    (#donchian-exits-2026-12-11) Ячейки фиксации прибыли (tp2r, half1r_be,
    chandelier3) и входа без закрытия (intrabar). compact=true — только
    сводная таблица. В фоне; опрашивать без refresh (refresh=true — пересчитать)."""
    from services import donchian_tf_test

    return donchian_tf_test.start_or_get(str(tf or "").strip().lower(), refresh=refresh, compact=compact)


@router.get("/donchian-wfo", dependencies=[Depends(require_owner_action)])
def analytics_donchian_wfo(tf: str = "1d", refresh: bool = False, compact: bool = False):
    """(#donchian-wfo-2026-12-16) Подбор настроек Дончиана под таймфрейм tf
    (1w, 1d, 4h, 1h, 15m, 5m): сетка канал × выход (канал или ступенчатый
    трейлинг с безубытком) × EMA/ADX/Choppiness, лонг и шорт раздельно,
    walk-forward по 4 фолдам — настройки для фолда выбираются только по
    прошлым сделкам, вердикт (donchian_universe, пороги по ТФ) — по сделкам вне
    выборки против случайного входа (несколько входов на сделку). Опорные
    клетки — правило 07.12 и правило из видео 16.12. Итог пишется в книгу
    таймфрейма; книга торгует выбором стороны, если tf в DONCHIAN_WFO_APPLY
    (выше бумаги — только при accept стороны). compact=true — сводная таблица и
    фолды. В фоне; опрашивать без refresh."""
    from services import donchian_wfo

    return donchian_wfo.start_or_get(str(tf or "").strip().lower(), refresh=refresh, compact=compact)


@router.get("/donchian-probe", dependencies=[Depends(require_owner_action)])
def analytics_donchian_probe(tf: str = "15m", side: str = "long", cells: str = "", preset: str = "",
                             refresh: bool = False, compact: bool = False):
    """(#donchian-probe-2026-12-17) Проба фиксированных клеток Дончиана: та же
    механика и тот же контроль, что у опорных клеток подбора (вся история, на
    сделку несколько случайных входов той же стороны с теми же выходами),
    вердикт donchian_universe с порогами ТФ — и разбор: R до издержек,
    издержки, причины выхода, сколько сделок дошло до +0.5R/+1R/+2R. Без
    cells — набор be05, заданный до замера (запрос владельца 17.12: лонги
    M15/M5 с безубытком на +0.5R). side: long | short | both. В книги не
    пишется. compact=true — сводная таблица. В фоне; опрашивать без refresh."""
    from services import donchian_probe

    return donchian_probe.start_or_get(tf, cells=cells, preset=preset, side=side, refresh=refresh,
                                       compact=compact)


@router.get("/donchian-risk-sim", dependencies=[Depends(require_owner_action)])
def analytics_donchian_risk_sim(tf: str = "4h", refresh: bool = False):
    """(#donchian-risk-sim-2026-12-17) Риск книги Дончиана по таймфрейму:
    сделки вне выборки сторон, получивших accept подбора, — через один счёт
    книги (риск × капитал, лимит плеча DONCHIAN_MAX_LEVERAGE, одна позиция на
    символ, переоценка в полночь) на сетке риска 0.2–1%; блочный бутстреп
    годовой просадки (2000 траекторий, блоки 7 дней у H1/H4, 30 у D1);
    рекомендованный риск — наибольший с p95 ≤ 35% и p99 ≤ 50%. Риск книг не
    меняет (ключ DONCHIAN_RISK_BY_TF ставится коммитом). В фоне; опрашивать
    без refresh."""
    from services import donchian_risk_sim

    return donchian_risk_sim.start_or_get(tf, refresh=refresh)


@router.get("/donchian-coins", dependencies=[Depends(require_owner_action)])
def analytics_donchian_coins(tf: str = "1d", refresh: bool = False):
    """(#donchian-coins-2026-12-28) Ревизия монет Дончиана по всей истории ТФ:
    клетка, которой книга торгует сейчас (по группе и стороне), по каждой монете
    против случайного входа в том же фолде; категории stable_plus / stable_minus
    / mixed / few по половинам; проверка вперёд — помогает ли исключение монет,
    отобранных только по прошлым фолдам (правила A и B), против исключения
    наугад. Плюс сделки самой книги по монетам. Фоновый расчёт: первый запрос
    запускает, следующие возвращают статус или итог. Торговлю не меняет."""
    from services import donchian_coins

    return donchian_coins.start_or_get(tf, refresh=refresh)


@router.get("/session-gate", dependencies=[Depends(require_owner_action)])
def analytics_session_gate():
    """(#session-gate-2026-12-17) Окна входа каскада asia (00–08 UTC) и sun_mon
    (вс и пн UTC): история до 18.12 по частям и половинам и проверка вперёд по
    правилу, заданному до неё (services/session_gate.py): внутри и вне окна по
    ≥150 сделок, разница среднего R ≤ −0.10 и верх 95% интервала (бутстрэп по
    дням UTC) < 0 — accept; разница ≥ 0 или 600 сделок в окне без accept —
    reject. Фантомы не считаются. Ничего не меняет; блок включается
    SESSION_GATE_MODE=enforce."""
    from services import session_gate

    db = SessionLocal()
    try:
        return session_gate.report(session_gate.load_rows(db))
    finally:
        db.close()



@router.get("/signal-entry", dependencies=[Depends(require_owner_action)])
def analytics_signal_entry():
    """(#signal-path-2026-12-05) Исполненные и неисполненные сигналы — ход цены
    от момента сигнала: видит ли сигнал направление, или лимит набирает
    проигравших. Ничего не меняет."""
    from services.market_path import signal_entry_report

    db = SessionLocal()
    try:
        return signal_entry_report(db)
    finally:
        db.close()


@router.get("/signal-direction", dependencies=[Depends(require_owner_action)])
def analytics_signal_direction():
    """(#signal-direction-2026-12-05) Угадывает ли сигнал направление: что раньше,
    +1R или −1R, и обратная сделка на тех же ценах — по движкам и половинам.
    Диагностика; ничего не меняет."""
    from services.market_path import signal_direction_report

    db = SessionLocal()
    try:
        return signal_direction_report(db)
    finally:
        db.close()


@router.get("/pullback-entry", dependencies=[Depends(require_owner_action)])
def analytics_pullback_entry(engine: str = "trend"):
    """(#pullback-entry-2026-12-05) Лимит на откате 0.25/0.5 исходного R
    (ожидание 1 ч / 4 ч) вместо входа по сигналу — на ходе цены, по половинам.
    Ничего не меняет."""
    from services.market_path import pullback_entry_report

    db = SessionLocal()
    try:
        return pullback_entry_report(db, engine=engine)
    finally:
        db.close()


@router.get("/entry-slices", dependencies=[Depends(require_owner_action)])
def analytics_entry_slices(engine: str = "trend", min_bucket: int = 15):
    """(#entry-slices-2026-12-05) Где у входа движка есть плюс: срезы по
    признакам входа, пороги только из первой половины, проверка на второй —
    по журналу и по ходу цены. Ничего не меняет."""
    from services.market_path import entry_slices_report

    db = SessionLocal()
    try:
        return entry_slices_report(db, engine=engine, min_bucket=max(5, int(min_bucket)))
    finally:
        db.close()


@router.get("/tp1-distance", dependencies=[Depends(require_owner_action)])
def analytics_tp1_distance(window_hours: float = 2160.0, trade_mode: str | None = None,
                           side: str | None = None, max_rows: int = 4000):
    """(#tp1-distance-2026-09-12) Где ставить TP1.

    Гейт на TP1 и ширина стопа проверены и закрыты. Здесь TP1 переносится на
    долю j нынешней дистанции, и каждая сделка проигрывается по траектории при
    нынешних правилах (фиксация доли на TP1, стоп остатка на нём же).
    Ничего не меняет — только показания.
    """
    from services.tp1_distance_curve import build

    db = SessionLocal()
    try:
        return build(db, window_hours=window_hours, trade_mode=trade_mode,
                     side=side, max_rows=max_rows)
    finally:
        db.close()


@router.get("/early-exits", dependencies=[Depends(require_owner_action)])
def analytics_early_exits(reason: str = "breakeven_lock", window_hours: float = 2160.0,
                          max_rows: int = 4000):
    """(#be-lock-leak-2026-09-12) Сделки с заданной причиной закрытия: вход,
    выход, пик, издержки и ожидаемый пол замка — с разбивкой спот/своп.

    Первый вопрос — почему `breakeven_lock` теряет в среднем 0.66 USDT на
    сделке: тик проваливается под пол или пол не покрывает круг издержек.
    Ничего не меняет — только показания.
    """
    from services.early_exit_forensics import build

    db = SessionLocal()
    try:
        return build(db, reason=reason, window_hours=window_hours, max_rows=max_rows)
    finally:
        db.close()


@router.get("/after-stop", dependencies=[Depends(require_owner_action)])
def analytics_after_stop(window_hours: float = 2160.0, same_side: bool = False,
                         max_rows: int = 6000):
    """(#after-stop-2026-09-12) Доля стопов и деньги следующей сделки в
    зависимости от того, чем закончилась прошлая по тому же символу и сколько
    часов прошло. Проверка гипотезы из разбора стопов 12.09: после стопа 43.8%
    стопов против 27.8% без истории. Ничего не блокирует — только показания.
    """
    from services.after_stop_report import build

    db = SessionLocal()
    try:
        return build(db, window_hours=window_hours, same_side=same_side, max_rows=max_rows)
    finally:
        db.close()


@router.get("/tp1-conditional", dependencies=[Depends(require_owner_action)])
def analytics_tp1_conditional(window_hours: float = 720.0, marker: str = "geometric",
                              max_rows: int = 4000):
    """(#tp1-conditional-2026-09-04) Сколько стоит сделка, дошедшая до TP1.

    Гейт достижимости решает по `tp2_hit >= 1/(1+RR_tp2)` — точке безубыточности
    БИНАРНОЙ ставки. Выход давно не бинарный: частичная фиксация, перенос стопа,
    трейл. Замер 04.09: TP1 берётся в 15–33%, TP2 — ни разу, а RR до TP1 около
    0.32–0.47, то есть бинарная формула потребовала бы 68–76%.

    Отсюда считается честный порог: частота достижения TP1, при которой сделка
    выходит в ноль ПРИ ИЗМЕРЕННЫХ исходах обеих ветвей. Свободных параметров
    нет — оба ожидания взяты из истории, а не предположены.

    `marker=actual` — по реальной частичной фиксации, `geometric` (по умолчанию)
    — по MFE против дистанции TP1, то есть так, как рассуждает сам гейт.

    Ничего не блокирует и не меняет — только показания.
    """
    from services.tp1_conditional_expectancy import build

    db = SessionLocal()
    try:
        return build(db, window_hours=window_hours, marker=marker, max_rows=max_rows)
    finally:
        db.close()


@router.get("/tp1-overshoot", dependencies=[Depends(require_owner_action)])
def analytics_tp1_overshoot(window_hours: float = 720.0, side: str | None = None,
                            max_rows: int = 4000):
    """(#tp1-overshoot-2026-09-10) Что происходит с позицией ПОСЛЕ TP1.

    Перед постройкой гейта на TP1: как часто сделка перешагивает TP1, насколько
    далеко уходит, сколько потом отдаёт — и отрабатывает ли трейл после TP1,
    когда его условие наступает. Считается по траектории сделки, а не по
    итоговым полям.

    Ничего не блокирует и не меняет — только показания.
    """
    from services.tp1_overshoot import build

    db = SessionLocal()
    try:
        return build(db, window_hours=window_hours, side=side, max_rows=max_rows)
    finally:
        db.close()


@router.get("/entry-gate-census", dependencies=[Depends(require_owner_action)])
def analytics_entry_gate_census(window_hours: float = 24.0, max_rows: int = 20000):
    """(#entry-gate-census-2026-09-04) Что на самом деле не пускает входы.

    04.09 при активном рынке за час не прошёл ни один вход, и ни одна
    блокировка не была связана с уверенностью — правки оценки поток не резали.
    Держат два гейта: условия ТЗ (почти всегда `adx_rising`) и достижимость TP2.

    Главное число отчёта — `sole_enforce_blocker`: у скольких событий
    `adx_rising` ЕДИНСТВЕННОЕ не прошедшее enforce-условие. Ослабление порога
    способно открыть вход только для них.

    Ничего не блокирует и не меняет — только показания.
    """
    from services.entry_gate_census import build

    db = SessionLocal()
    try:
        return build(db, window_hours=window_hours, max_rows=max_rows)
    finally:
        db.close()


@router.get("/depth-coverage", dependencies=[Depends(require_owner_action)])
def analytics_depth_coverage(limit: int = 200):
    """(#depth-failopen-2026-07-27) Сколько входов прошло БЕЗ данных стакана.

    Depth-гейт устроен fail-open: при обрыве WS-фида вход пропускается без
    подтверждения потоком. Это осознанный выбор (движок не должен вставать
    из-за фида), но проверка при этом отключается МОЛЧА — а такие молчаливые
    отключения уже дважды оказывались дорогими.

    Повод для метрики: ADA #288 (26.07) — единственный вход периода с
    `entry_depth.fresh = false`, результат −3.26 USDT, весь минус окна. В те же
    часы гейт десятки раз блокировал ADA-шорты с OBI 0.52–0.89 против входа.
    Одного случая мало, чтобы менять торговую логику, — поэтому здесь счётчик,
    по которому решение можно будет принять на статистике.
    """
    db = SessionLocal()
    try:
        limit = min(max(int(limit or 200), 20), 2000)
        signals = (
            db.query(Signal)
            .filter(Signal.status == "closed")
            .order_by(Signal.id.desc())
            .limit(limit)
            .all()
        )
        verified: list[float] = []
        unverified: list[float] = []
        unverified_ids: list[int] = []
        for s in signals:
            depth = (s.plan_json or {}).get("entry_depth") or {}
            pnl = float(s.closed_net_pnl or 0.0)
            if depth.get("fresh") is False:
                unverified.append(pnl)
                if len(unverified_ids) < 30:
                    unverified_ids.append(int(s.id))
            elif depth:
                verified.append(pnl)

        def _stats(rows: list[float]) -> dict:
            if not rows:
                return {"count": 0, "net_pnl_usdt": 0.0, "avg_pnl_usdt": None, "winrate_pct": None}
            wins = sum(1 for v in rows if v > 0)
            return {
                "count": len(rows),
                "net_pnl_usdt": round(sum(rows), 6),
                "avg_pnl_usdt": round(sum(rows) / len(rows), 6),
                "winrate_pct": round(wins / len(rows) * 100, 1),
            }

        return {
            "status": "ok",
            "sample_limit": limit,
            "with_depth_confirmation": _stats(verified),
            "without_depth_confirmation": _stats(unverified),
            "unverified_signal_ids": unverified_ids,
            "note": (
                "without_depth_confirmation — входы, где WS-фид молчал и depth-гейт "
                "пропустил вслепую (fail-open). Если их средний результат устойчиво "
                "хуже — есть основание не пускать вход без подтверждения потоком "
                "или снижать по нему риск. Малая выборка решением не является."
            ),
        }
    finally:
        db.close()


@router.get("/mfe-mae", dependencies=[Depends(require_owner_action)])
def analytics_mfe_mae(limit: int = 500, window_hours: float | None = None):
    """(#mfe-mae-2026-07-10) MFE/MAE-профиль по символам в разрезе regime +
    дневная динамика. Заменяет ручной мониторинг по Telegram-отчётам.

    capture_rate: доля пикового хода, реально забранная закрытием — главный
    индикатор качества exit-политики. Считается портфельно:
    sum(result_pct) / sum(mfe_pct) по сделкам с MFE ≥ 0.2%.
    edge_ratio = avg_mfe / |avg_mae| — качество входов.
    """
    from datetime import timedelta as _td

    from services.entry_drift_report import entry_mode, entry_notional_usdt

    db = SessionLocal()
    try:
        limit = min(max(int(limit or 500), 20), 5000)
        signals = (
            db.query(Signal)
            .filter(Signal.status == "closed")
            .order_by(Signal.id.desc())
            .limit(limit)
            .all()
        )
        if window_hours is not None and float(window_hours) > 0:
            cutoff = datetime.now(timezone.utc) - _td(hours=float(window_hours))
            signals = [
                s for s in signals
                if s.closed_at is not None
                and (s.closed_at if s.closed_at.tzinfo else s.closed_at.replace(tzinfo=timezone.utc)) >= cutoff
            ]

        def _f(value):
            try:
                return float(value)
            except Exception:
                return None

        rows = []
        for s in signals:
            plan = s.plan_json or {}
            lifecycle = plan.get("lifecycle") or {}
            mfe = _f(lifecycle.get("mfe_pct"))
            mae = _f(lifecycle.get("mae_pct"))
            if mfe is None and mae is None:
                continue
            # (#analytics-capture-2026-07-27) Записанный result_pct не может быть
            # выше пика, которого сделка достигала. Фантомные филлы нарушали это
            # и давали capture > 100% — метрика качества выходов показывала, что
            # мы забираем больше, чем рынок дал.
            _result = _f(s.result_pct) or 0.0
            if mfe is not None and _result > mfe:
                _result = mfe
            rows.append({
                "symbol": s.symbol,
                "regime": str(plan.get("regime") or plan.get("trade_mode") or "unknown"),
                "side": s.side,
                # (#entry-mode-quality-2026-09-19) Способ входа как ось разбора.
                # Замер форы показал, что рыночные входы теряют, а перенесённые
                # зарабатывают, — но по одному PnL нельзя отличить «вход хуже по
                # существу» от «цена исполнения хуже». MFE/MAE отвечают именно
                # на первый вопрос: они про ход, который рынок дал после входа.
                "entry_mode": entry_mode(plan),
                "notional_usdt": entry_notional_usdt(s, plan),
                "mfe": mfe if mfe is not None else 0.0,
                "mae": mae if mae is not None else 0.0,
                "missed": _f(lifecycle.get("missed_profit_pct")),
                "result_pct": _result,
                "net_pnl": _f(s.closed_net_pnl) or 0.0,
                "ptn": bool(lifecycle.get("positive_then_negative")),
                "closed_at": s.closed_at,
            })

        def _agg(bucket_rows):
            n = len(bucket_rows)
            if n == 0:
                return None
            mfes = [r["mfe"] for r in bucket_rows]
            maes = [r["mae"] for r in bucket_rows]
            missed = [r["missed"] for r in bucket_rows if r["missed"] is not None]
            avg_mfe = sum(mfes) / n
            avg_mae = sum(maes) / n

            # (#analytics-capture-2026-07-27) Было среднее ОТНОШЕНИЙ
            # result_pct/mfe_pct — метрика ломалась на выбросах: сделка с
            # mfe 0.29% и результатом −1.04% даёт −356% и в одиночку топит бакет.
            # На боевых 14 сделках это уводило capture с честных 34.3% до 13.0%,
            # а в бакетах символ×режим (n=1..3) делало метрику нечитаемой.
            # Портфельная доля sum(result)/sum(mfe) отвечает на нужный вопрос:
            # какую часть суммарного предложенного хода мы реально забрали.
            eligible = [r for r in bucket_rows if r["mfe"] >= 0.2]
            mfe_sum = sum(r["mfe"] for r in eligible)
            capture_pct = (
                round(sum(r["result_pct"] for r in eligible) / mfe_sum * 100, 2)
                if eligible and mfe_sum > 0
                else None
            )
            # Медиана рядом — устойчива к выбросам и показывает типичную сделку,
            # а не вклад в общий результат. Расхождение с портфельной = перекос
            # выборки (несколько сделок делают всю картину).
            ratios = sorted(r["result_pct"] / r["mfe"] for r in eligible)
            capture_median_pct = (
                round(ratios[len(ratios) // 2] * 100, 2) if ratios else None
            )
            return {
                "count": n,
                "avg_mfe_pct": round(avg_mfe, 4),
                "avg_mae_pct": round(avg_mae, 4),
                "max_mfe_pct": round(max(mfes), 4),
                "worst_mae_pct": round(min(maes), 4),
                "avg_missed_pct": round(sum(missed) / len(missed), 4) if missed else None,
                "edge_ratio": round(avg_mfe / abs(avg_mae), 3) if avg_mae < 0 else None,
                "capture_rate_pct": capture_pct,
                "capture_rate_median_pct": capture_median_pct,
                "capture_sample_count": len(eligible),
                "net_pnl_usdt": round(sum(r["net_pnl"] for r in bucket_rows), 6),
                "ptn_rate_pct": round(sum(1 for r in bucket_rows if r["ptn"]) / n * 100, 2),
            }

        by_symbol_regime: dict = {}
        by_regime: dict = {}
        by_entry_mode: dict = {}
        by_entry_mode_regime: dict = {}
        for r in rows:
            by_symbol_regime.setdefault(f"{r['symbol']}|{r['regime']}", []).append(r)
            by_regime.setdefault(r["regime"], []).append(r)
            by_entry_mode.setdefault(r["entry_mode"], []).append(r)
            by_entry_mode_regime.setdefault(f"{r['entry_mode']}|{r['regime']}", []).append(r)

        symbol_regime_items = []
        for key, bucket in by_symbol_regime.items():
            symbol, regime = key.split("|", 1)
            agg = _agg(bucket)
            if agg:
                symbol_regime_items.append({"symbol": symbol, "regime": regime, **agg})
        symbol_regime_items.sort(key=lambda x: x["net_pnl_usdt"])

        regime_items = []
        for regime, bucket in by_regime.items():
            agg = _agg(bucket)
            if agg:
                regime_items.append({"regime": regime, **agg})
        regime_items.sort(key=lambda x: x["net_pnl_usdt"])

        # Дневная динамика (по дате закрытия, UTC) — сырьё для тренд-графика.
        daily_buckets: dict = {}
        for r in rows:
            if r["closed_at"] is None:
                continue
            day = str(r["closed_at"].date())
            daily_buckets.setdefault(day, []).append(r)
        daily = []
        for day in sorted(daily_buckets.keys()):
            agg = _agg(daily_buckets[day])
            if agg:
                daily.append({"date": day, **agg})

        # (#analytics-capture-2026-07-27) Сводный capture по всей выборке —
        # ровно та цифра, которая должна стоять на верхней карточке дашборда.
        # Раньше там висел `mfe_capture_rate` из /signal-quality, а это ДОЛЯ
        # ЗАКРЫТИЙ по причине `adaptive_mfe_capture`, а не доля забранного пика.
        overall = _agg(rows) or {}

        # (#entry-mode-quality-2026-09-19) Разрез по способу входа. Главное здесь
        # `edge_ratio`: он про ход, который рынок дал ПОСЛЕ входа, и от цены
        # исполнения не зависит — то есть отвечает, хуже ли сам вход, а не его
        # цена. Нормировка на номинал в `net_pnl_per_notional_pct`: рыночные
        # сделки крупнее, и сравнивать их в USDT напрямую нельзя.
        def _entry_bucket(bucket_rows: list[dict]) -> dict | None:
            agg = _agg(bucket_rows)
            if not agg:
                return None
            notional = sum(r["notional_usdt"] for r in bucket_rows)
            net = agg["net_pnl_usdt"]
            return {
                **agg,
                "avg_notional_usdt": round(notional / len(bucket_rows), 2) if notional else None,
                "net_pnl_per_notional_pct": round(net / notional * 100, 4) if notional else None,
            }

        entry_mode_items = []
        for mode, bucket in by_entry_mode.items():
            agg = _entry_bucket(bucket)
            if agg:
                entry_mode_items.append({"entry_mode": mode, **agg})
        entry_mode_items.sort(key=lambda x: x["net_pnl_per_notional_pct"] or 0.0)

        entry_mode_regime_items = []
        for key, bucket in by_entry_mode_regime.items():
            mode, regime = key.split("|", 1)
            agg = _entry_bucket(bucket)
            if agg:
                entry_mode_regime_items.append({"entry_mode": mode, "regime": regime, **agg})
        entry_mode_regime_items.sort(key=lambda x: x["net_pnl_per_notional_pct"] or 0.0)

        return {
            "status": "ok",
            "sample_count": len(rows),
            "window_hours": window_hours,
            "overall": overall,
            "by_regime": regime_items,
            "by_symbol_regime": symbol_regime_items,
            "by_entry_mode": entry_mode_items,
            "by_entry_mode_regime": entry_mode_regime_items,
            "daily": daily[-30:],
        }
    finally:
        db.close()


@router.get("/symbol-performance", dependencies=[Depends(require_owner_action)])
def analytics_symbol_performance(lookback: int = 12, window_hours: float | None = None):
    db = SessionLocal()
    try:
        bot = db.query(Bot).filter(Bot.name == "Main Robot").first()
        # (#showcase-window-lied-2026-09-20) Витрина показывает ЖИВОЕ окно.
        # Прежде она молча брала SYMBOL_PERF_SUMMARY_WINDOW_HOURS (30 дней),
        # потому что при живом окне в сутки была бы пустой. Причина отпала —
        # живое окно 168 ч, — а расхождение осталось и врало: на 720 ч XRP
        # выглядел убыточным и урезанным, на боевых 168 он прибылен и идёт в
        # полный размер. Оператор видел не то, что делает робот.
        # Шире — по явному ?window_hours=720.
        live_window = float(getattr(settings, "SYMBOL_PERF_WINDOW_HOURS", 168.0))
        wh = window_hours if window_hours is not None else live_window
        return SymbolPerformanceSummaryService().summarize(
            db, bot=bot, lookback=lookback, window_hours=wh,
        )
    finally:
        db.close()


@router.get("/expectancy", dependencies=[Depends(require_owner_action)])
def analytics_expectancy(window_hours: float | None = None, limit: int = 2000):
    """(#expectancy-2026-07-27) Ожидание на сделку по символам и причинам входа.

    Win-rate как критерий отбора вводит в заблуждение: на боевых #264–282 он
    составил 67% при ожидании −0.251% на сделку. Здесь считается то, по чему
    осмысленно сравнивать: сколько приносит одна средняя сделка после издержек.
    """
    from services.expectancy import symbol_expectancy

    db = SessionLocal()
    try:
        return symbol_expectancy(db, window_hours=window_hours, limit=limit)
    finally:
        db.close()


@router.get("/venue-expectancy", dependencies=[Depends(require_owner_action)])
def analytics_venue_expectancy(window_hours: float = 720.0, limit: int = 2000):
    """(#venue-expectancy-2026-07-27) Ожидание раздельно по spot/swap.

    Round-trip spot ≈0.40% против swap ≈0.10%. При средней победе порядка 0.09%
    смешивать их в одной статистике нельзя — разница определяет знак.
    Здесь же сверка booked против achievable: положительный разрыв означает
    запись результата лучше рынка, то есть повтор фантомных филлов.
    """
    from services.venue_expectancy import by_venue

    db = SessionLocal()
    try:
        return by_venue(db, window_hours=window_hours, limit=limit)
    finally:
        db.close()


@router.get("/symbol-policy-replay", dependencies=[Depends(require_owner_action)])
def analytics_symbol_policy_replay(lookback: int = 12, sample_limit: int = 25):
    return SymbolPolicyReplayService().replay_path(
        "storage/ml/trade_outcomes.jsonl",
        lookback=lookback,
        sample_limit=sample_limit,
    )


@router.get("/signal-quality", dependencies=[Depends(require_owner_action)])
def analytics_signal_quality(limit: int = 200, only_lifecycle: bool = False):
    db = SessionLocal()
    try:
        limit = min(max(limit, 1), 1000)
        signals = (
            db.query(Signal)
            .filter(Signal.status == "closed")
            .order_by(Signal.id.desc())
            .limit(limit)
            .all()
        )
        total_closed = len(signals)
        lifecycle_count = legacy_count = went_positive = positive_then_negative = 0
        stop_loss_count = breakeven_count = trailing_count = 0
        post_tp1_stop_count = mfe_capture_count = tp2_count = 0
        mfe_values: list = []
        mae_values: list = []
        missed_values: list = []
        result_values: list = []
        net_pnl_values: list = []
        costs_values: list = []
        by_reason: dict = {}
        by_reason_money: dict = {}
        items = []

        trailing_reasons = {"protective_trailing_stop", "adaptive_trailing_stop", "trend_trailing_stop"}
        post_tp1_reasons = {"adaptive_post_tp1_stop", "post_tp1_lock_stop"}
        mfe_capture_reasons = {"adaptive_mfe_capture"}

        for s in signals:
            plan = s.plan_json or {}
            lifecycle = plan.get("lifecycle") or {}
            has_lifecycle = bool(lifecycle)
            lifecycle_count += has_lifecycle
            legacy_count += not has_lifecycle
            if only_lifecycle and not has_lifecycle:
                continue

            reason = s.closed_reason or lifecycle.get("close_reason") or "unknown"
            by_reason[reason] = by_reason.get(reason, 0) + 1
            net_pnl = float(s.closed_net_pnl) if s.closed_net_pnl is not None else None
            total_cost = float(s.closed_total_cost) if s.closed_total_cost is not None else None
            result_pct = float(s.result_pct) if s.result_pct is not None else None

            if reason not in by_reason_money:
                by_reason_money[reason] = {"count": 0, "net_pnl": 0.0, "costs": 0.0,
                                            "avg_result_pct": 0.0, "_result_values": []}
            by_reason_money[reason]["count"] += 1
            if net_pnl is not None:
                by_reason_money[reason]["net_pnl"] += net_pnl
                net_pnl_values.append(net_pnl)
            if total_cost is not None:
                by_reason_money[reason]["costs"] += total_cost
                costs_values.append(total_cost)
            if result_pct is not None:
                by_reason_money[reason]["_result_values"].append(result_pct)
                result_values.append(result_pct)

            stop_loss_count += reason == "stop_loss"
            breakeven_count += reason == "breakeven_stop"
            trailing_count += reason in trailing_reasons
            post_tp1_stop_count += reason in post_tp1_reasons
            mfe_capture_count += reason in mfe_capture_reasons
            tp2_count += reached_tp2(reason, plan)
            went_positive += bool(lifecycle.get("went_positive"))
            positive_then_negative += bool(lifecycle.get("positive_then_negative"))

            if lifecycle.get("mfe_pct") is not None:
                mfe_values.append(float(lifecycle["mfe_pct"]))
            if lifecycle.get("mae_pct") is not None:
                mae_values.append(float(lifecycle["mae_pct"]))
            if lifecycle.get("missed_profit_pct") is not None:
                missed_values.append(float(lifecycle["missed_profit_pct"]))

            items.append({
                "id": s.id, "symbol": s.symbol, "side": s.side, "grade": s.grade,
                "status": s.status, "result_pct": s.result_pct,
                "closed_reason": s.closed_reason, "closed_net_pnl": s.closed_net_pnl,
                "closed_total_cost": s.closed_total_cost, "has_lifecycle": has_lifecycle,
                "mfe_pct": lifecycle.get("mfe_pct"), "mae_pct": lifecycle.get("mae_pct"),
                "missed_profit_pct": lifecycle.get("missed_profit_pct"),
                "positive_then_negative": lifecycle.get("positive_then_negative"),
                "entry_price": lifecycle.get("entry_price"),
                "max_profit_price": lifecycle.get("max_profit_price"),
                "max_drawdown_price": lifecycle.get("max_drawdown_price"),
                "exit_price": lifecycle.get("exit_price"),
                "close_reason": lifecycle.get("close_reason") or s.closed_reason,
            })

        def avg(values):
            return round(sum(values) / len(values), 4) if values else 0.0

        for reason, row in by_reason_money.items():
            values = row.pop("_result_values", [])
            row["net_pnl"] = round(row["net_pnl"], 6)
            row["costs"] = round(row["costs"], 6)
            row["avg_result_pct"] = avg(values)

        lc = lifecycle_count or 1
        return {
            "status": "ok", "total_closed": total_closed,
            "lifecycle_count": lifecycle_count, "legacy_count": legacy_count,
            "only_lifecycle": only_lifecycle, "went_positive": went_positive,
            "positive_then_negative": positive_then_negative,
            "positive_then_negative_rate": round((positive_then_negative / lc * 100), 2) if lifecycle_count else 0.0,
            "stop_loss_count": stop_loss_count, "breakeven_count": breakeven_count,
            "trailing_count": trailing_count, "post_tp1_stop_count": post_tp1_stop_count,
            "mfe_capture_count": mfe_capture_count, "tp2_count": tp2_count,
            "tp2_rate": round((tp2_count / lc * 100), 2) if lifecycle_count else 0.0,
            "trailing_rate": round((trailing_count / lc * 100), 2) if lifecycle_count else 0.0,
            "post_tp1_stop_rate": round((post_tp1_stop_count / lc * 100), 2) if lifecycle_count else 0.0,
            "mfe_capture_rate": round((mfe_capture_count / lc * 100), 2) if lifecycle_count else 0.0,
            "avg_mfe_pct": avg(mfe_values), "avg_mae_pct": avg(mae_values),
            "avg_missed_profit_pct": avg(missed_values),
            "avg_result_pct": avg(result_values), "avg_net_pnl_usdt": avg(net_pnl_values),
            "avg_costs_usdt": avg(costs_values),
            "total_net_pnl_usdt": round(sum(net_pnl_values), 6),
            "total_costs_usdt": round(sum(costs_values), 6),
            "by_reason": by_reason, "by_reason_money": by_reason_money, "items": items,
        }
    finally:
        db.close()


@router.get("/grade-c-audit", dependencies=[Depends(require_owner_action)])
def analytics_grade_c_audit(date_from: str | None = None):
    db = SessionLocal()
    try:
        q = db.query(Signal)
        if date_from:
            dt = datetime.fromisoformat(str(date_from).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            q = q.filter(Signal.created_at >= dt)
        total = q.count()
        grade_c = q.filter(Signal.grade == "C").count()
        opened_like = q.filter(Signal.status.in_(["published", "opened", "tp1", "breakeven", "closed"]))
        opened_total = opened_like.count()
        opened_c = opened_like.filter(Signal.grade == "C").count()
        return {
            "status": "ok", "date_from": date_from, "total_signals": total,
            "grade_c_signals": grade_c,
            "grade_c_share_pct": round((grade_c / total * 100), 2) if total else 0.0,
            "opened_family_total": opened_total, "opened_family_grade_c": opened_c,
            "opened_family_grade_c_share_pct": round((opened_c / opened_total * 100), 2) if opened_total else 0.0,
        }
    finally:
        db.close()


@router.get("/daily-quality-report", dependencies=[Depends(require_owner_action)])
def analytics_daily_quality_report(hours: int = 24):
    return _daily_quality_cached(int(hours))


@ttl_cache(60.0)
def _daily_quality_cached(hours: int):
    db = SessionLocal()
    try:
        return DailyQualityReportService(hours=hours).build(
            db=db,
            equity_usdt=float(getattr(settings, "RISK_EQUITY_USDT", 1000.0)),
        )
    finally:
        db.close()


@router.get("/entry-drift", dependencies=[Depends(require_owner_action)])
def analytics_entry_drift(limit: int = 500, window_hours: float | None = None):
    """(#entry-drift-2026-09-19) Насколько бумажный результат опирается на цену,
    которой в live не будет.

    Зона входа переносит сделку к стенке или микро-VWAP и берёт цену ЛУЧШЕ
    рынка, а бумага считает такой вход исполненным всегда. Live шлёт рыночный
    ордер и книжит фактический филл. Разница копится на каждой перенесённой
    сделке; здесь видно её размер и результат без неё.
    """
    from services.entry_drift_report import report as _entry_drift

    db = SessionLocal()
    try:
        return _entry_drift(db, limit=limit, window_hours=window_hours)
    finally:
        db.close()


@router.get("/crt-quality", dependencies=[Depends(require_owner_action)])
def analytics_crt_quality(limit: int = 500, window_hours: float | None = None):
    """(#crt-quality-2026-09-20) Где внутри CRT деньги.

    CRT — единственный убыточный движок на чистой неделе OKX, и пять его
    порогов в проде ослаблены против дефолта. «CRT теряет» и «теряет
    определённая часть CRT» ведут к разным решениям; отличить их можно только
    разрезом по собственной геометрии движка.
    """
    from services.crt_quality_report import report as _crt

    db = SessionLocal()
    try:
        return _crt(db, limit=limit, window_hours=window_hours)
    finally:
        db.close()
