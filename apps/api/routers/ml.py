from fastapi import APIRouter, Depends
from core.db import SessionLocal
from core.security import require_owner_action
from services.ml_outcome_stats import MLOutcomeStatsService
from services.ml_trade_logger import MLTradeLogger

router = APIRouter(prefix="/ml", tags=["ml"])


@router.get("/status", dependencies=[Depends(require_owner_action)])
def ml_status():
    """Статус ML-контура: режимы, качество моделей, доступность компонентов."""
    from services.ml_intelligence_hub import get_ml_hub
    
    hub = get_ml_hub()
    return hub.health()


@router.get("/shadow-report", dependencies=[Depends(require_owner_action)])
def ml_shadow_report():
    """Отчёт Shadow mode: прогноз vs факт по закрытым сделкам.
    
    Используется для калибровки модели и оценки live AUC.
    """
    from services.ml_outcome_stats import MLOutcomeStatsService
    
    stats_service = MLOutcomeStatsService()
    return stats_service.shadow_report()


@router.get("/evaluate", dependencies=[Depends(require_owner_action)])
def ml_evaluate_candidate(
    confidence: float = 60.0,
    grade: str = "B",
    side: str = "long",
    regime: str = "reversal",
    net_rr_tp1: float = 1.5,
    net_rr_tp2: float = 3.0,
):
    """Тестовая оценка кандидата через ML Intelligence Hub.
    
    Для использования в production вызывайте hub.evaluate_candidate() напрямую из robot_loop.
    """
    from services.ml_intelligence_hub import get_ml_hub
    
    hub = get_ml_hub()
    candidate = {
        "confidence": confidence,
        "grade": grade,
        "side": side,
        "regime": regime,
        "net_rr_tp1": net_rr_tp1,
        "net_rr_tp2": net_rr_tp2,
    }
    decision = hub.evaluate_candidate(candidate)
    return decision.to_dict()


@router.get("/outcomes/summary", dependencies=[Depends(require_owner_action)])
def ml_outcomes_summary():
    return MLOutcomeStatsService().safe_summary()


@router.get("/exit-replay", dependencies=[Depends(require_owner_action)])
def ml_exit_replay(limit: int = 2000, profile: str = "trend"):
    """(#audit-traj) Offline A/B exit-параметров по траекториям закрытых сделок.

    (#backtest-trend-2026-07-27) Профиль по умолчанию — `trend`. Раньше эндпоинт
    умел только scalp/range и молча пропускал трендовый контур, то есть основную
    массу сделок и ровно то место, где сидит потолок прибыли.
    """
    # (#exit-replay-async-2026-12-05) Перебор ~430 наборов по ~1000 траекторий
    # шёл дольше 2 минут: страница Back test висела и падала по таймауту.
    # Считаем в фоне один раз на 15 минут, отвечаем готовым или статусом.
    return _exit_replay_cached(str(profile).lower(), int(limit))


_REPLAY: dict = {}
_REPLAY_TTL_SEC = 900.0


def _exit_replay_cached(profile: str, limit: int, *, run_sync: bool = False) -> dict:
    import threading
    import time

    from services.exit_replay import build as build_scalp, build_trend

    key = (profile if profile == "scalp" else "trend", limit)
    ent = _REPLAY.get(key)
    now = time.time()
    if ent and ent.get("result") is not None and now - ent["at"] < _REPLAY_TTL_SEC:
        return {**ent["result"], "computed_at": ent["at"]}

    def work():
        try:
            res = build_scalp(limit=limit) if key[0] == "scalp" else build_trend(limit=limit)
            _REPLAY[key] = {"result": res, "at": time.time(), "running": False}
        except Exception as exc:  # noqa: BLE001
            _REPLAY[key] = {"result": {"status": "error", "message": str(exc)[:300]},
                            "at": time.time(), "running": False}

    if run_sync:
        work()
        return _REPLAY[key]["result"]
    if not (ent and ent.get("running")):
        _REPLAY[key] = {**(ent or {}), "running": True, "started": now}
        threading.Thread(target=work, daemon=True).start()
    stale = (ent or {}).get("result")
    if stale is not None:  # старый результат лучше пустого экрана — с пометкой
        return {**stale, "computed_at": ent.get("at"), "refreshing": True}
    return {"status": "computing", "profile": key[0],
            "message": "Перебор параметров считается в фоне (1–3 минуты). Страница обновится сама."}


@router.get("/walk-forward", dependencies=[Depends(require_owner_action)])
def ml_walk_forward(regime: str = "trend", folds: int = 4, limit: int = 2000):
    """(#walk-forward-2026-07-27) Out-of-sample оценка подбора exit-параметров.

    `/ml/exit-replay` подбирает и оценивает на ОДНОЙ выборке — это in-sample,
    и его лидер систематически красивее правды. Здесь параметры выбираются на
    прошлых фолдах и применяются к следующему без права пересмотра.
    """
    from services.exit_replay import walk_forward

    return walk_forward(regime=regime, folds=folds, limit=limit)


@router.get("/walk-forward/history", dependencies=[Depends(require_owner_action)])
def ml_walk_forward_history(limit: int = 60):
    """История регулярных прогонов: виден дрейф оптимума во времени."""
    from services.walkforward_monitor import history

    return history(limit=limit)


@router.post("/outcomes/backfill", dependencies=[Depends(require_owner_action)])
def ml_outcomes_backfill(limit: int = 500):
    db = SessionLocal()
    try:
        return MLTradeLogger().log_unlogged_closed_signals(db, limit=limit)
    finally:
        db.close()
