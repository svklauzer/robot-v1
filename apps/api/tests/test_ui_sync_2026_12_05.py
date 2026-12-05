"""Синхронизация API и страниц дашборда (#ui-sync-2026-12-05)."""
def test_exit_replay_is_computed_in_background_and_cached(monkeypatch):
    import time
    from routers import ml as ml_router
    from services import exit_replay

    calls = []
    monkeypatch.setattr(exit_replay, "build_trend", lambda limit=2000: calls.append(limit) or {"status": "ok", "n": 1})
    ml_router._REPLAY.clear()
    first = ml_router._exit_replay_cached("trend", 10)
    assert first["status"] in ("computing", "ok")
    for _ in range(50):
        if ml_router._REPLAY.get(("trend", 10), {}).get("result"):
            break
        time.sleep(0.02)
    second = ml_router._exit_replay_cached("trend", 10)
    assert second["status"] == "ok" and len(calls) == 1


def test_shadow_report_exposes_cohort_and_judges_current_version(tmp_path):
    import json
    from services.ml_features import FEATURE_VERSION
    from services.ml_outcome_stats import MLOutcomeStatsService

    path = tmp_path / "o.jsonl"
    rows = []
    for i in range(30):
        rows.append({"signal_id": i, "status": "closed", "ml_score": 0.3 + (i % 5) / 10,
                     "closed_net_pnl": 1.0 if i % 2 else -1.0, "net_pnl_stop": -1.0,
                     "ml_feature_version": FEATURE_VERSION if i < 12 else FEATURE_VERSION - 1})
    path.write_text("\n".join(json.dumps(r) for r in rows))
    rep = MLOutcomeStatsService(path=path).shadow_report()
    assert rep["cohort"]["current_n"] == 12 and rep["cohort"]["legacy_n"] == 18
    assert rep["scored_closed"] == 12



def test_ttl_cache_reuses_result_and_reports_age():
    from services.ttl_cache import ttl_cache

    calls = []

    @ttl_cache(60.0)
    def heavy(x):
        calls.append(x)
        return {"x": x}

    a, b, c = heavy(1), heavy(1), heavy(2)
    assert calls == [1, 2] and a["x"] == b["x"] == 1 and "cache_age_sec" in b
