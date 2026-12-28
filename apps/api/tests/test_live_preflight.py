"""Проверка счёта перед включением live (#live-preflight-2026-09-16).

(#bury-cascade-2026-12-28) Каскад удалён: рубильники и рынки — Дончиана,
символы робота на бирже — live-позиции книг. Проверки сайзинга, порогов,
дневного лимита, гейтов допуска и позиций из paper каскада удалены вместе с ним.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from core.config import settings
from services import live_preflight as lp
from services.live_executor import LiveExecutor
from services.live_preflight import LivePreflight

XRP = "XRP/USDT:USDT"
BTC = "BTC/USDT:USDT"


class _Exchange:
    UNIFIED_TRADING_ACCOUNT = True

    def __init__(self, *, free=600.0, balance_error=None, account=None, positions=None,
                 orders=None, stops=None, sizes=None):
        self.free = free
        self.balance_error = balance_error
        self.account = account if account is not None else {"hedged": False, "blocker": None, "info": {}}
        self.positions = positions or []
        self.orders = orders or {}
        self.stops = stops or {}
        self.sizes = sizes if sizes is not None else {XRP: 100.0, BTC: 0.01}
        self.writes: list = []

    def fetch_balance(self, params=None):
        if self.balance_error:
            raise self.balance_error
        return {"USDT": {"free": self.free, "total": self.free + 100}}

    def fetch_derivatives_account(self):
        return self.account

    def contract_size(self, symbol):
        return self.sizes.get(symbol)

    def fetch_positions(self):
        return self.positions

    def fetch_open_orders(self, symbol=None):
        return self.orders.get(symbol, [])

    def fetch_open_stop_orders(self, symbol):
        return self.stops.get(symbol, [])

    def __getattr__(self, name):
        if name.startswith(("create", "cancel", "set_")):
            raise AssertionError(f"preflight вызвал изменяющий метод {name}")
        raise AttributeError(name)


@pytest.fixture(autouse=True)
def _settings(monkeypatch):
    monkeypatch.setattr(settings, "ACTIVE_EXCHANGE", "okx")
    monkeypatch.setattr(settings, "DONCHIAN_SYMBOLS", "XRP/USDT,BTC/USDT", raising=False)
    monkeypatch.setattr(settings, "DONCHIAN_EXTRA_SYMBOLS", "", raising=False)
    for key in ("OKX_API_KEY", "OKX_API_SECRET", "OKX_API_PASSPHRASE"):
        monkeypatch.setattr(settings, key, "set")
    monkeypatch.setattr(settings, "DONCHIAN_MARGIN_MODE", "isolated", raising=False)
    monkeypatch.setattr(settings, "DONCHIAN_EXECUTION_MODE", "paper", raising=False)
    monkeypatch.setattr(settings, "DONCHIAN_LIVE_ENABLED", False, raising=False)
    monkeypatch.setattr(settings, "ENABLE_FUTURES", True)
    monkeypatch.setattr(settings, "ENABLE_FUTURES_EXECUTION", True)
    monkeypatch.setattr(lp, "TESTED_CCXT_VERSION", __import__("ccxt").__version__)
    monkeypatch.setattr(type(settings), "production_blockers", lambda self: [])
    # чистый счёт: доля Дончиана помещается, live-позиций у книг нет
    from services import capital_envelopes

    monkeypatch.setattr(capital_envelopes, "money_plan", lambda db=None, asking=None: {
        "rows": [], "used_pct": 0.0, "reserve_pct": 100.0, "blocked": {}, "paper": []})
    monkeypatch.setattr(LivePreflight, "_robot_live_symbols", staticmethod(lambda: set()))
    monkeypatch.setattr(LivePreflight, "_donchian_live_now", staticmethod(lambda: False))


class _Bot:
    config_json: dict = {}


def _run(exchange, bot=None):
    executor = LiveExecutor.__new__(LiveExecutor)
    executor.client = exchange
    return LivePreflight(executor).run(None, bot or _Bot())


def _check(result, check_id):
    return next(c for c in result["checks"] if c["id"] == check_id)


def test_clean_account_is_ready_and_lists_the_donchian_switches():
    result = _run(_Exchange())

    assert result["ready"] is True, [c for c in result["checks"] if c["status"] == "fail"]
    assert {"DONCHIAN_EXECUTION_MODE", "DONCHIAN_LIVE_ENABLED"} <= set(result["switches_to_flip"])
    assert "ACTIVE_EXCHANGE" not in result["switches_to_flip"]
    assert not {"ROBOT_MODE", "TRADING_MODE", "ENABLE_LIVE_ORDERS", "LIVE_EXECUTION_MODE"} & \
        {s["key"] for s in result["switches"]}, "рубильники каскада удалены вместе с ним"
    assert _check(result, "exchange_activity")["status"] == "ok"
    assert result["live_now"] is False


def test_the_markets_are_the_donchian_universe():
    result = _run(_Exchange())
    assert _check(result, "markets")["status"] == "ok" and "2 символов" in _check(result, "markets")["detail"]
    assert LivePreflight._universe() == sorted([BTC, XRP])


def test_account_mode_blocker_fails():
    blocker = "okx_account_mode_spot_only: переключить Trading mode"
    result = _run(_Exchange(account={"hedged": False, "blocker": blocker}))

    assert result["ready"] is False
    assert _check(result, "account_mode")["status"] == "fail"


def test_rejected_key_fails_access():
    result = _run(_Exchange(balance_error=PermissionError("50113 Invalid Sign")))

    assert result["ready"] is False
    assert "50113" in _check(result, "balance")["detail"]


def test_missing_keys_fail(monkeypatch):
    monkeypatch.setattr(settings, "OKX_API_PASSPHRASE", "")
    assert _check(_run(_Exchange()), "api_keys")["status"] == "fail"


def test_unknown_contract_size_fails():
    result = _run(_Exchange(sizes={XRP: 100.0}))
    assert _check(result, "markets")["symbols"] == [BTC]


def test_manual_trading_is_reported_not_blocking():
    exchange = _Exchange(
        positions=[
            {"symbol": BTC, "side": "long", "contracts": 3.0, "marginMode": "isolated"},
            {"symbol": XRP, "side": "long", "contracts": 5.0, "marginMode": "cross"},
        ],
        orders={XRP: [{"id": "m1", "clientOrderId": None, "side": "buy"}]},
        stops={BTC: [{"id": "m2", "clientOrderId": "", "side": "sell"},
                     {"id": "r1", "clientOrderId": "rbtdchsl00aa", "side": "buy"}]},
    )
    result = _run(exchange)

    assert result["ready"] is True
    mixing = _check(result, "manual_positions_mixing")
    assert mixing["status"] == "warn" and [p["symbol"] for p in mixing["positions"]] == [BTC]
    manual = _check(result, "manual_activity")
    assert manual["status"] == "info" and len(manual["orders"]) == 2 and len(manual["positions"]) == 1
    leftovers = _check(result, "robot_leftovers")
    assert leftovers["status"] == "warn" and leftovers["orders"][0]["id"] == "r1"


def test_a_donchian_live_position_and_its_stop_are_the_robots(monkeypatch):
    monkeypatch.setattr(LivePreflight, "_robot_live_symbols", staticmethod(lambda: {BTC}))
    exchange = _Exchange(
        positions=[{"symbol": BTC, "side": "long", "contracts": 3.0, "marginMode": "isolated"}],
        stops={BTC: [{"id": "r1", "clientOrderId": "rbtdchsl00aa", "side": "sell"}]},
    )
    result = _run(exchange)
    assert _check(result, "exchange_activity")["status"] == "ok"


def test_kill_switch_is_reported():
    class _On:
        config_json = {"kill_switch_enabled": True, "kill_switch_reason": "owner"}

    assert _check(_run(_Exchange(), _On()), "kill_switch")["status"] == "warn"


def test_config_blockers_fail(monkeypatch):
    monkeypatch.setattr(type(settings), "production_blockers", lambda self: ["OWNER_API_TOKEN is not set"])
    result = _run(_Exchange())
    assert result["ready"] is False and _check(result, "production_blockers")["status"] == "fail"


def test_untested_ccxt_version_warns(monkeypatch):
    monkeypatch.setattr(lp, "TESTED_CCXT_VERSION", "0.0.1")
    assert _check(_run(_Exchange()), "ccxt_version")["status"] == "warn"


def test_preflight_runs_only_on_demand():
    main = (Path(__file__).resolve().parents[1] / "main.py").read_text(encoding="utf-8")
    assert main.count("LivePreflight()") == 1
    endpoint = main.split('@app.get("/live/preflight"', 1)[1].split("\n@app.", 1)[0]
    assert "require_owner_action" in endpoint and "asyncio.to_thread" in endpoint


def test_health_page_renders_the_preflight():
    page = (Path(__file__).resolve().parents[2] / "web" / "app" / "health" / "page.tsx").read_text(encoding="utf-8")
    assert 'apiGet("/live/preflight")' in page
    for field in ("switches_to_flip", "preflight.switches", "sw.ok", "sw.current", "sw.required",
                  "check.title", "check.detail", "check.status", "preflight.ready"):
        assert field in page, field
    for status in (lp.OK, lp.INFO, lp.WARN, lp.FAIL):
        assert f"{status}:" in page.split("const PREFLIGHT_MARK", 1)[1].split("\n", 1)[0]


def _pinned_ccxt() -> str:
    line = next(l for l in (Path(__file__).resolve().parents[1] / "requirements.txt")
                .read_text(encoding="utf-8").splitlines() if l.strip().startswith("ccxt"))
    assert "==" in line, f"ccxt в requirements.txt не закреплён: {line!r}"
    return line.split("==", 1)[1].strip()


def _declared_tested_ccxt() -> str:
    # Из исходника, а не из модуля: autouse-фикстура подменяет константу
    # установленной версией, и подмена скрыла бы именно то расхождение,
    # которое здесь проверяется.
    source = (Path(__file__).resolve().parents[1] / "services" / "live_preflight.py").read_text(encoding="utf-8")
    return source.split("TESTED_CCXT_VERSION = ", 1)[1].split("\n", 1)[0].strip().strip('"')


def test_tested_ccxt_version_matches_the_pin():
    """Версия, на которой проверены формы запросов, и версия в requirements.txt —
    одно и то же. 19.09 они разъехались молча: зависимость была не закреплена,
    прод собрался на 4.5.78, константа осталась на 4.5.77, и расхождение увидел
    только preflight на проде."""
    assert _declared_tested_ccxt() == _pinned_ccxt()


def test_request_shapes_run_on_the_pinned_ccxt():
    """Тесты форм проверяют ровно ту версию, что стоит в окружении. Здесь видно,
    та ли это версия: в CI зависимости ставятся из requirements.txt, значит
    формы проверяются на закреплённой; локальное окружение может отставать."""
    import ccxt

    if ccxt.__version__ != _pinned_ccxt():
        pytest.skip(f"окружение не по requirements.txt: стоит {ccxt.__version__}, "
                    f"закреплена {_pinned_ccxt()} — формы проверит CI")
    assert _declared_tested_ccxt() == ccxt.__version__
