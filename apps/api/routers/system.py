from fastapi import APIRouter, Depends
from pydantic import BaseModel
from core.config import settings
from core.db import SessionLocal
from core.security import require_owner_action
from models.bot import Bot
from services.live_safety import LiveSafetyService
from services.market_connectivity import MarketConnectivityService
from services.product_e2e_smoke import ProductE2ESmokeService
from services.telegram_delivery_log import TelegramDeliveryLog
from services.signal_broadcaster import SignalBroadcaster
from services.telegram_router import TelegramRouter

router = APIRouter(prefix="/system", tags=["system"])


class KillSwitchRequest(BaseModel):
    enabled: bool = True
    reason: str | None = "owner_request"


class KillSwitchSmokeRequest(BaseModel):
    reason: str | None = "owner_smoke"


class ProductE2ESmokeRequest(BaseModel):
    telegram_user_id: str | None = None
    plan_code: str = "vip_30"
    persist: bool = False


@router.get("/live-safety", dependencies=[Depends(require_owner_action)])
def system_live_safety():
    db = SessionLocal()
    try:
        bot = db.query(Bot).filter(Bot.name == "Main Robot").first()
        return LiveSafetyService().snapshot(db=db, bot=bot)
    finally:
        db.close()


@router.post("/kill-switch", dependencies=[Depends(require_owner_action)])
def system_kill_switch(payload: KillSwitchRequest):
    db = SessionLocal()
    try:
        bot = db.query(Bot).filter(Bot.name == "Main Robot").first()
        if not bot:
            return {"status": "error", "error": "bot_not_found"}
        state = LiveSafetyService().set_kill_switch(
            db=db, bot=bot, enabled=payload.enabled, reason=payload.reason
        )
        db.commit()
        return {"status": "ok", "live_safety": state}
    except Exception as e:
        db.rollback()
        return {"status": "error", "error": str(e)}
    finally:
        db.close()


@router.post("/kill-switch-smoke", dependencies=[Depends(require_owner_action)])
def system_kill_switch_smoke(payload: KillSwitchSmokeRequest | None = None):
    db = SessionLocal()
    try:
        bot = db.query(Bot).filter(Bot.name == "Main Robot").first()
        if not bot:
            return {"status": "error", "error": "bot_not_found"}
        request = payload or KillSwitchSmokeRequest()
        result = LiveSafetyService().kill_switch_smoke(db=db, bot=bot, reason=request.reason)
        db.rollback()
        return result
    except Exception as e:
        db.rollback()
        return {"status": "error", "error": str(e)}
    finally:
        db.close()


@router.post("/product-e2e-smoke", dependencies=[Depends(require_owner_action)])
def system_product_e2e_smoke(payload: ProductE2ESmokeRequest | None = None):
    db = SessionLocal()
    request = payload or ProductE2ESmokeRequest()
    try:
        result = ProductE2ESmokeService().run(
            db, telegram_user_id=request.telegram_user_id, plan_code=request.plan_code
        )
        result["persisted"] = bool(request.persist)
        if request.persist:
            db.commit()
        else:
            db.rollback()
        return result
    except Exception as e:
        db.rollback()
        return {"status": "error", "ok": False, "error": f"{type(e).__name__}: {e}"}
    finally:
        db.close()


@router.get("/exchange-diagnostics", dependencies=[Depends(require_owner_action)])
def system_exchange_diagnostics(timeout: float = 8.0):
    """(#htx-outage-2026-07-26) Почему биржа недоступна: DNS / TCP / TLS / HTTP.

    Запускать С САМОГО инстанса — проверяет сеть именно из ДЦ, где живёт сервис.
    Логи ccxt дают только `htx GET <url>` без причины; здесь причина названа явно,
    включая гео-блокировку (403/451) и подсказку, какой хост живой.
    """
    from services.exchange_diagnostics import diagnose

    return diagnose(timeout=timeout)


@router.get("/exchange-diagnostics-all", dependencies=[Depends(require_owner_action)])
def system_exchange_diagnostics_all(timeout: float = 8.0):
    """(#okx-satellite-2026-09-02) Тот же разбор DNS/TCP/TLS/HTTP, но для ОБЕИХ
    бирж сразу, плюс active_exchange — независимо от того, какая сейчас
    торгует. Отдельный эндпоинт от /exchange-diagnostics (HTX-only, старая
    форма ответа) — существующие потребители того ответа не задеты."""
    from services.exchange_diagnostics import diagnose_all

    return diagnose_all(timeout=timeout)


@router.get("/capital-envelopes", dependencies=[Depends(require_owner_action)])
def system_capital_envelopes():
    """(#capital-envelopes-2026-08-21, #bury-cascade-2026-12-28) Конверт капитала.

    После удаления каскада, сетки и арбитража (28.12) деньгами торгует один
    контур — Дончиан. Капитал — капитал робота на бирже (свободные USDT свопов
    + маржа и результат live-позиций Дончиана); биржа недоступна — null, это не
    ноль. Доля, занятая маржа и правило «≤ 100% у контуров с деньгами»."""
    from services import capital_envelopes as envelopes

    equity, source = None, None
    try:
        from services import donchian_live

        equity, info = donchian_live.robot_capital()
        source = ("капитал робота на бирже: свободные USDT свопов + маржа и результат live-позиций Дончиана"
                  if equity is not None else f"биржа не ответила ({(info or {}).get('source')})")
    except Exception as e:  # noqa: BLE001 — страница не падает из-за биржи
        source = f"капитал не прочитан: {type(e).__name__}"

    shares = envelopes.effective_shares()
    configured = envelopes.configured_shares()
    money = envelopes.money_plan()
    money_rows = {r["contour"]: r for r in money["rows"]}
    # плечо позиции Дончиана своё (ликвидация дальше стопа); здесь потолок
    lev = max(1.0, min(float(getattr(settings, "DONCHIAN_MAX_LEVERAGE", 10.0) or 1.0),
                       float(getattr(settings, "LIVE_MAX_LEVERAGE", 5.0) or 1.0)))
    contours, total_used = [], 0.0
    for key in envelopes.MONEY_ORDER:
        pct = float(shares.get(key, 0.0))
        envelope = round(equity * pct / 100.0, 2) if equity is not None else None
        used = envelopes.used_usdt(key)
        if used is not None:
            total_used += used
        contours.append({
            "contour": key,
            "label": "Дончиан (live-книги)",
            "configured_pct": configured.get(key, 0.0),
            "effective_pct": pct,
            "envelope_usdt": envelope,
            "leverage": int(lev) if float(lev).is_integer() else lev,
            "leverage_note": "потолок; плечо позиции — ликвидация дальше стопа",
            "notional_usdt": round(envelope * lev, 2) if envelope is not None else None,
            "used_usdt": round(used, 2) if used is not None else None,
            "over_envelope": bool(used is not None and envelope is not None and used > envelope + 0.01),
            "note": (shares.get("_detail") or {}).get(key),
            "money": key in money_rows,
            "money_blocked": (money["blocked"] or {}).get(key),
        })
    return {
        "equity_usdt": round(equity, 2) if equity is not None else None,
        "equity_is_margin": True,
        "equity_source": source,
        "used_total_usdt": round(total_used, 2),
        "configured_total_pct": round(sum(configured.values()), 2),
        "money_total_pct": round(float(money["used_pct"]), 2),
        "released_pct": round(float(shares.get("_released_pct", 0.0)), 2),
        # остаток до 100% у контуров с деньгами — запас на просадку и комиссии
        "reserve_pct": round(float(money["reserve_pct"]), 2),
        "contours": contours,
        "money": money,
    }


@router.get("/config-effective", dependencies=[Depends(require_owner_action)])
def system_config_effective():
    """Действующее значение каждой настройки и откуда оно взято.

    (#three-places-2026-09-07) Мест НЕ два, а три: дефолт в config.py, значение
    в render.yaml и значение в дашборде Render. Первые два раньше и назывались
    здесь — но `source` их не различает и различить не может: в окружении
    процесса запись из блупринта и запись из дашборда неотличимы.

    Разница между ними при этом существенная: ключ с `value:` в блупринте
    возвращается синком к записанному, ключ с `sync: false` или отсутствующий в
    блупринте — нет. Поэтому `source: env` читается как «перекрыто окружением»,
    а не как «перекрыто render.yaml»: второе — догадка, и один раз она уже
    стоила времени (OKX_MARKET_TYPE не было ни там, ни там).
    """
    from services.config_inspector import effective_config

    return effective_config()


@router.get("/egress-history", dependencies=[Depends(require_owner_action)])
def system_egress_history(hours: float = 24.0):
    """(#egress-monitor-2026-07-26) Доказательная база для тикета в поддержку.

    Временной ряд доступности внешних хостов, замеренный С САМОГО инстанса, с
    контрольной группой (Cloudflare/Google/Telegram). `outage_windows` — готовый
    список окон с временными метками: именно то, что просит поддержка и чего
    нет на глобальной статус-странице платформы.
    """
    from services.egress_monitor import history

    return history(hours=hours)


@router.get("/readiness", dependencies=[Depends(require_owner_action)])
def system_readiness():
    from services.ttl_cache import ttl_cache  # noqa: F401 — см. _readiness_cached

    return _readiness_cached()


def _readiness_uncached():
    """(#bury-cascade-2026-12-28) Готовность без удалённых контуров: блокеры
    настроек и kill switch — жёсткие; сбои доставки Telegram и размыкатель
    рыночных данных — предупреждения (в live — тоже жёсткие)."""
    db = SessionLocal()
    try:
        telegram_delivery = TelegramDeliveryLog().summary(db, hours=24)
        bot = db.query(Bot).filter(Bot.name == "Main Robot").first()
        live_safety = LiveSafetyService().snapshot(db=db, bot=bot)
        market_connectivity = MarketConnectivityService().check("BTC/USDT")

        hard_blockers = list(settings.production_blockers())
        hard_blockers.extend(live_safety.get("blockers", []))

        soft_warnings: list[str] = []
        if telegram_delivery.get("failed", 0) > 0:
            soft_warnings.append("telegram delivery has failures in the last 24h")
        if market_connectivity.get("breaker_blocked"):
            soft_warnings.extend(
                market_connectivity.get("blockers") or ["market connectivity breaker is blocked"]
            )

        if settings.is_live_enabled:
            hard_blockers.extend(soft_warnings)
            soft_warnings = []

        is_paper_mode = not settings.is_live_enabled
        effective_status = (
            "ready" if not hard_blockers and not soft_warnings
            else ("paper_ready" if is_paper_mode and not hard_blockers else "blocked")
        )
        return {
            "status": effective_status,
            "ready": not hard_blockers,
            "paper_mode": is_paper_mode,
            "hard_blockers": hard_blockers,
            "warnings": soft_warnings,
            "blockers": hard_blockers,
            "telegram_delivery": telegram_delivery,
            "live_safety": live_safety,
            "market_connectivity": market_connectivity,
        }
    finally:
        db.close()


# ── Telegram test helpers (/system/test-telegram-* used by health page) ──────

@router.post("/test-telegram-owner", dependencies=[Depends(require_owner_action)])
async def test_telegram_owner():
    await TelegramRouter().owner_alert("SYSTEM HEALTH TEST", "Owner Telegram alerts работают.")
    return {"status": "sent"}


@router.post("/test-telegram-free", dependencies=[Depends(require_owner_action)])
async def test_telegram_free():
    await SignalBroadcaster().send_message(
        settings.TELEGRAM_FREE_SIGNALS_CHAT_ID,
        "🧪 FREE channel test: система Finmt работает.",
    )
    return {"status": "sent"}


@router.post("/test-telegram-vip", dependencies=[Depends(require_owner_action)])
async def test_telegram_vip():
    await SignalBroadcaster().send_message(
        settings.TELEGRAM_VIP_SIGNALS_CHAT_ID,
        "🧪 VIP channel test: система Finmt работает.",
    )
    return {"status": "sent"}


from services.ttl_cache import ttl_cache as _ttl  # noqa: E402


@_ttl(30.0)
def _readiness_cached():
    return _readiness_uncached()
