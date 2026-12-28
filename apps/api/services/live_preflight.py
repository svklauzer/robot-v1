"""Проверка счёта перед включением live (#live-preflight-2026-09-16).

Цель владельца: пуск live = выбрать биржу и переключить рубильники. Здесь по
кнопке, только чтением, проверяется всё, что этому мешает или что стоит знать
до первой реальной сделки: версия ccxt, ключи, доступ, режим счёта, конверт
капитала, спецификации рынков, ручная торговля владельца на символах робота,
остатки прошлого live, kill switch, блокеры конфигурации — и какие рубильники
осталось переключить.

(#bury-cascade-2026-12-28) Внутридневной каскад удалён: рубильники и рынки —
Дончиана (DONCHIAN_EXECUTION_MODE, DONCHIAN_LIVE_ENABLED, книги в live,
вселенная книг). Проверки сайзинга, гейтов допуска и позиций из paper каскада
удалены вместе с ним; правило перехода книг — /donchian/live.

Ничего не меняет ни в системе, ни на бирже. Приватные запросы идут только по
вызову владельца, не в фоне.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from core.config import settings
from services.market_routing import _swap_symbol, from_payload as route_from_payload

# Формы запросов OKX/HTX проверены на этой версии (tests/test_live_margin_mode.py,
# tests/test_exchange_stop.py собирают запросы настоящим ccxt без сети).
# Версия закреплена в requirements.txt, и тест держит эти два места вместе:
# 19.09 прод уехал на 4.5.78 при незакреплённой зависимости, а константа
# осталась на 4.5.77 — preflight увидел расхождение уже на проде.
TESTED_CCXT_VERSION = "4.5.78"

OK, WARN, FAIL, INFO = "ok", "warn", "fail", "info"


class LivePreflight:
    def __init__(self, executor=None):
        if executor is None:
            from services.live_executor import LIVE_EXECUTOR

            executor = LIVE_EXECUTOR
        self.executor = executor
        self.checks: list[dict[str, Any]] = []

    def _add(self, check_id: str, status: str, title: str, detail: str | None = None, **data) -> None:
        self.checks.append({"id": check_id, "status": status, "title": title, "detail": detail, **data})

    # ── рубильники ─────────────────────────────────────────────────────────────
    @staticmethod
    def switches() -> list[dict[str, Any]]:
        """Рубильники live Дончиана (#bury-cascade-2026-12-28)."""
        def row(key, required, ok):
            return {"key": key, "current": getattr(settings, key, None), "required": required, "ok": bool(ok)}

        timeframes = [t for t in str(getattr(settings, "DONCHIAN_LIVE_TIMEFRAMES", "") or "").split(",") if t.strip()]
        return [
            row("ACTIVE_EXCHANGE", "okx — live Дончиана сделан и проверен только для OKX",
                str(settings.active_exchange) == "okx"),
            row("DONCHIAN_EXECUTION_MODE", "live",
                str(getattr(settings, "DONCHIAN_EXECUTION_MODE", "")).lower() == "live"),
            row("DONCHIAN_LIVE_ENABLED", True, bool(getattr(settings, "DONCHIAN_LIVE_ENABLED", False))),
            row("DONCHIAN_LIVE_TIMEFRAMES", "хотя бы одна книга", bool(timeframes)),
            row("ENABLE_FUTURES", True, bool(getattr(settings, "ENABLE_FUTURES", False))),
        ]

    # ── проверка ───────────────────────────────────────────────────────────────
    def run(self, db, bot=None) -> dict[str, Any]:
        self.checks = []
        exchange = settings.active_exchange
        client = self.executor.client

        self._check_ccxt()
        self._check_keys(exchange)
        self._check_balance()
        account = self._check_account_mode(client)
        self._check_capital_envelopes()
        universe = self._universe()
        self._check_markets(client, universe)
        self._check_exchange_activity(client, universe, self._robot_live_symbols())
        self._check_kill_switch(bot)
        self._check_production_blockers()

        switches = self.switches()
        to_flip = [s for s in switches if not s["ok"]]
        failed = [c for c in self.checks if c["status"] == FAIL]
        return {
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "exchange": exchange,
            # Готовность счёта и системы; рубильники — отдельным списком.
            "ready": not failed,
            "live_now": self._donchian_live_now(),
            "account": account,
            "checks": self.checks,
            "switches": switches,
            "switches_to_flip": [s["key"] for s in to_flip],
            "summary": {status: sum(1 for c in self.checks if c["status"] == status)
                        for status in (OK, INFO, WARN, FAIL)},
        }

    @staticmethod
    def _universe() -> list[str]:
        """Своп-символы книг Дончиана (основная и расширенная группы)."""
        from services.donchian_engine import _symbols

        return sorted({_swap_symbol(s) for s in _symbols()})

    @staticmethod
    def _robot_live_symbols() -> set[str]:
        """Своп-символы live-позиций Дончиана: их позиции и стопы на бирже — робота."""
        try:
            from services.donchian_live import _book_states

            return {_swap_symbol(sym) for st in _book_states() for sym, p in st["positions"].items()
                    if str(p.get("mode")) == "live"}
        except Exception:  # noqa: BLE001
            return set()

    @staticmethod
    def _donchian_live_now() -> bool:
        try:
            from services import donchian_engine as de
            from services import donchian_live as dl

            return any(dl.effective_mode(de.get_book(tf))[0] == "live" for tf in de.active_timeframes())
        except Exception:  # noqa: BLE001
            return False

    def _check_capital_envelopes(self) -> None:
        """(#money-envelopes-2026-12-28) Доля Дончиана — не больше 100% капитала."""
        try:
            from services import capital_envelopes as env

            plan = env.money_plan(asking=env.DONCHIAN)
        except Exception as exc:  # noqa: BLE001
            self._add("capital_envelopes", FAIL, "Конверт капитала", f"не посчитан: {exc}")
            return
        blocked = plan["blocked"].get(env.DONCHIAN)
        if blocked:
            self._add("capital_envelopes", FAIL, "Конверт капитала", blocked, plan=plan)
            return
        parts = ", ".join(f"{r['label']} {r['share_pct']:g}%" for r in plan["rows"])
        self._add("capital_envelopes", OK, "Конверт капитала",
                  f"в деньгах: {parts}; запас {plan['reserve_pct']:g}%", plan=plan)

    def _check_ccxt(self) -> None:
        try:
            import ccxt

            version = str(ccxt.__version__)
        except Exception as exc:  # noqa: BLE001
            self._add("ccxt_version", FAIL, "ccxt", f"не импортируется: {exc}")
            return
        if version == TESTED_CCXT_VERSION:
            self._add("ccxt_version", OK, "ccxt", f"{version} — на ней проверены формы запросов", value=version)
        else:
            self._add("ccxt_version", WARN, "ccxt",
                      f"стоит {version}, формы запросов OKX/HTX проверены на {TESTED_CCXT_VERSION}; "
                      f"ccxt в requirements.txt не закреплён", value=version)

    def _check_keys(self, exchange: str) -> None:
        if exchange == "okx":
            present = all(str(getattr(settings, k, "") or "") for k in
                          ("OKX_API_KEY", "OKX_API_SECRET", "OKX_API_PASSPHRASE"))
            names = "OKX_API_KEY, OKX_API_SECRET, OKX_API_PASSPHRASE"
        else:
            present = all(str(getattr(settings, k, "") or "") for k in ("HTX_API_KEY", "HTX_API_SECRET"))
            names = "HTX_API_KEY, HTX_API_SECRET"
        self._add("api_keys", OK if present else FAIL, "Ключи API",
                  "заданы" if present else f"не заданы: {names}")

    def _check_balance(self) -> float | None:
        total = 0.0
        seen = False
        details = {}
        for account in self.executor.execution_accounts():
            try:
                bal = self.executor.client.fetch_balance(params={"type": account}) or {}
                usdt = bal.get("USDT") or {}
                free = usdt.get("free") if isinstance(usdt, dict) else None
                details[account] = {"free": free, "total": usdt.get("total") if isinstance(usdt, dict) else None}
                if free is not None:
                    total += float(free)
                    seen = True
            except Exception as exc:  # noqa: BLE001
                self._add("balance", FAIL, "Доступ к счёту",
                          f"{account}: {type(exc).__name__}: {exc} — ключ, права (чтение+торговля) или IP")
                return None
        if not seen:
            self._add("balance", FAIL, "Доступ к счёту", "USDT на счёте исполнения не найден", accounts=details)
            return None
        self._add("balance", OK, "Доступ к счёту", f"свободно {round(total, 2)} USDT", accounts=details)
        return total

    def _check_account_mode(self, client) -> dict:
        fetch = getattr(client, "fetch_derivatives_account", None)
        if not callable(fetch):
            self._add("account_mode", WARN, "Режим счёта", "биржа не отдаёт режим счёта")
            return {}
        try:
            state = fetch() or {}
        except Exception as exc:  # noqa: BLE001
            self._add("account_mode", FAIL, "Режим счёта", f"{type(exc).__name__}: {exc}")
            return {}
        if state.get("blocker"):
            self._add("account_mode", FAIL, "Режим счёта", str(state["blocker"]), info=state.get("info"))
        elif state.get("hedged") is None:
            self._add("account_mode", WARN, "Режим счёта",
                      "режим позиций не определён — ордера пойдут как для One-way", info=state.get("info"))
        else:
            mode = "Long/Short (hedge)" if state["hedged"] else "One-way"
            self._add("account_mode", OK, "Режим счёта", f"свопы торгуются, режим позиций {mode}",
                      info=state.get("info"))
        return {"hedged": state.get("hedged"), "blocker": state.get("blocker"), "info": state.get("info")}

    def _check_markets(self, client, universe: list[str]) -> None:
        getter = getattr(client, "contract_size", None)
        unknown = []
        for symbol in universe:
            try:
                size = getter(symbol) if callable(getter) else None
            except Exception:  # noqa: BLE001
                size = None
            if not size:
                unknown.append(symbol)
        if unknown:
            self._add("markets", FAIL, "Рынки свопов",
                      f"нет размера контракта: {', '.join(unknown)} — ордера по ним не уйдут", symbols=unknown)
        else:
            self._add("markets", OK, "Рынки свопов", f"{len(universe)} символов, размер контракта известен")

    def _check_exchange_activity(self, client, universe: list[str], robot_symbols: set[str]) -> None:
        from services.robot_orders import is_robot_order

        robot_margin = None
        try:
            robot_margin = self.executor.resolve_margin_mode(getattr(settings, "DONCHIAN_MARGIN_MODE", None))
        except ValueError:
            pass
        robot_symbols = set(robot_symbols or ())

        manual_orders, robot_leftovers, mixing, separate = [], [], [], []
        try:
            positions = client.fetch_positions() or []
        except Exception as exc:  # noqa: BLE001
            self._add("exchange_activity", WARN, "Ручная торговля на символах робота",
                      f"позиции не прочитаны: {type(exc).__name__}: {exc}")
            positions = []
        for p in positions:
            if not isinstance(p, dict) or p.get("symbol") not in universe:
                continue
            try:
                if abs(float(p.get("contracts") or 0.0)) <= 0:
                    continue
            except (TypeError, ValueError):
                continue
            row = {"symbol": p.get("symbol"), "side": p.get("side"), "contracts": p.get("contracts"),
                   "margin_mode": p.get("marginMode")}
            if p.get("symbol") in robot_symbols:
                continue
            if robot_margin and str(p.get("marginMode") or "").lower() == robot_margin:
                mixing.append(row)
            else:
                separate.append(row)

        for symbol in universe:
            for fetch_name in ("fetch_open_orders", "fetch_open_stop_orders"):
                fetch = getattr(client, fetch_name, None)
                if not callable(fetch):
                    continue
                try:
                    orders = fetch(symbol) or []
                except Exception:  # noqa: BLE001
                    continue
                for order in orders:
                    row = {"symbol": symbol, "id": order.get("id"), "side": order.get("side"),
                           "kind": "stop" if fetch_name == "fetch_open_stop_orders" else "order"}
                    if is_robot_order(order):
                        if symbol not in robot_symbols:
                            robot_leftovers.append(row)
                    else:
                        manual_orders.append(row)

        if mixing:
            self._add("manual_positions_mixing", WARN, "Ручные позиции в режиме маржи робота",
                      f"{len(mixing)} позиций в режиме {robot_margin} на символах робота: при входе робота "
                      f"они сольются с его позицией на бирже. Робот закроет только свою долю, но ручные "
                      f"удобнее вести в другом режиме маржи", positions=mixing)
        if separate or manual_orders:
            self._add("manual_activity", INFO, "Ручная торговля владельца",
                      f"позиций в другом режиме маржи: {len(separate)}, ручных ордеров и стопов: "
                      f"{len(manual_orders)} — робот их не трогает, их маржа роботу недоступна",
                      positions=separate, orders=manual_orders[:50])
        if robot_leftovers:
            self._add("robot_leftovers", WARN, "Остатки прошлого live",
                      f"{len(robot_leftovers)} ордеров/стопов робота без открытой сделки робота — снять "
                      f"вручную: стоп закрыл бы следующую сделку по старой цене", orders=robot_leftovers)
        if not (mixing or separate or manual_orders or robot_leftovers):
            self._add("exchange_activity", OK, "Символы робота на бирже", "чужих позиций и ордеров нет")

    def _check_kill_switch(self, bot) -> None:
        config = dict(getattr(bot, "config_json", None) or {}) if bot is not None else {}
        if config.get("kill_switch_enabled"):
            self._add("kill_switch", WARN, "Kill switch", f"включён: {config.get('kill_switch_reason')}")
        else:
            self._add("kill_switch", OK, "Kill switch", "выключен")

    def _check_production_blockers(self) -> None:
        production = list(settings.production_blockers()) if hasattr(settings, "production_blockers") else []
        if production:
            self._add("production_blockers", FAIL, "Блокеры конфигурации", "; ".join(production),
                      blockers=production)
        else:
            self._add("production_blockers", OK, "Блокеры конфигурации", "нет")
