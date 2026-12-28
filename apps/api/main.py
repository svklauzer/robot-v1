"""Robot V1 API (#bury-cascade-2026-12-28).

28.12 владелец по выгрузке signals.json (1567 закрытых сделок, 12.06–28.12)
признал внутридневной каскад мёртвым: брутто ≈ 0, после издержек все 7 месяцев
в минусе. Вместе с ним удалены ML-фильтр, сетка v1/v2 и funding/cross-venue
арбитраж (перевеса нет). Торговое ядро — Дончиан (книги 1d/4h/1h,
services/donchian_*.py). Таблицы базы не тронуты: история сигналов, позиций,
хеджей и сеток осталась.

Фоновые циклы: книги Дончиана, подписки, доставка Telegram, сверка платежей,
замер исходящей сети, память процесса. Сделки книг уходят подписчикам в каналы
VIP/FREE (#donchian-signals-2026-12-28, services/donchian_signals.py).
"""
import asyncio
import logging
import time
from contextlib import asynccontextmanager
from uuid import uuid4

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import Session

import models  # noqa: F401 — все модели в metadata для create_all
from core.config import settings
from core.db import Base, engine, SessionLocal
from core.logging import get_logger, log_event
from core.security import hash_password, require_owner_action
from models.bot import Bot
from models.user import User
from services.audit_log import AuditLogService
from services.billing_service import BillingService
from services.payment_reconciliation import PaymentReconciliationService
from services.subscription_watchdog import SubscriptionWatchdog
from services.telegram_delivery_log import ensure_telegram_delivery_schema
from services.telegram_delivery_worker import TelegramDeliveryWorker

from routers.analytics import router as analytics_router
from routers.audit import router as audit_router
from routers.donchian import router as donchian_router
from routers.payments import router as payments_router
from routers.reports import router as reports_router
from routers.subscribers import router as subscribers_router
from routers.system import router as system_router
from routers.telegram import router as telegram_router

logger = get_logger(__name__)

donchian_task = None
donchian_loop_enabled = True
# (#donchian-signals-2026-12-28) сверка сигналов для каналов — отдельной задачей:
# пауза на лимите Telegram не задерживает тик книг
donchian_signals_task = None

subscription_task = None
subscription_loop_enabled = True

telegram_delivery_task = None
telegram_delivery_loop_enabled = True

payment_reconciliation_task = None
payment_reconciliation_loop_enabled = True

egress_monitor_task = None
memory_log_task = None


async def background_donchian_loop():
    """Книги Дончиана (#donchian-engine-2026-12-07, #donchian-universal-2026-12-10).

    Книга на каждый таймфрейм из DONCHIAN_TIMEFRAMES; книга вне списка с
    открытыми позициями доводит их до выхода без новых входов. Live-события
    (вход, выход, остановка, смена режима, стоп на бирже) уходят владельцу в
    Telegram (#donchian-live-2026-12-10). Тяжёлый расчёт — в потоке.

    (#bury-cascade-2026-12-28) Раньше тик жил в цикле сетки и не шёл бы без
    модуля сетки; сетка удалена — у Дончиана свой цикл.
    """
    global donchian_loop_enabled, donchian_signals_task

    await asyncio.sleep(35)
    dch = None
    while donchian_loop_enabled:
        interval = max(5.0, float(getattr(settings, "DONCHIAN_TICK_INTERVAL_SEC", 20.0) or 20.0))
        try:
            if bool(getattr(settings, "DONCHIAN_ENABLED", True)):
                if dch is None:
                    from services import donchian_engine as dch
                for book, allow_entries in await asyncio.to_thread(dch.books_to_tick):
                    if not book.has_work():
                        continue
                    res = await asyncio.to_thread(book.tick, None, allow_entries)
                    if res.get("opened") or res.get("closed") or res.get("errors"):
                        log_event(logger, logging.INFO, "donchian_tick", tf=book.tf,
                                  **{k: res[k] for k in ("opened", "closed", "skipped", "errors")})
                    for alert in res.get("alerts") or []:
                        try:
                            from services.signal_broadcaster import SignalBroadcaster

                            await SignalBroadcaster().send_owner_alert(alert["title"], alert["body"])
                        except Exception as e:  # noqa: BLE001 — алерт не роняет цикл
                            log_event(logger, logging.WARNING, "donchian_alert_failed", error=str(e))
                # (#donchian-signals-2026-12-28) сделки книг → каналы VIP/FREE;
                # одна сверка за раз, следующая — после её завершения
                if donchian_signals_task is None or donchian_signals_task.done():
                    donchian_signals_task = asyncio.create_task(_donchian_signals_sync())
        except Exception as e:  # noqa: BLE001
            log_event(logger, logging.ERROR, "donchian_loop_error", error_type=type(e).__name__, error=str(e))
        await asyncio.sleep(interval)


async def _donchian_signals_sync():
    """Сверка книг с реестром объявленных сигналов (services/donchian_signals.py).
    Ошибки остаются внутри: сверка пишет их в лог и в /reports/signals."""
    try:
        from services import donchian_signals

        await donchian_signals.sync()
    except Exception as e:  # noqa: BLE001
        log_event(logger, logging.ERROR, "donchian_signals_task_error", error_type=type(e).__name__, error=str(e))


async def background_subscription_loop():
    global subscription_loop_enabled

    await asyncio.sleep(10)

    while subscription_loop_enabled:
        db = SessionLocal()

        try:
            service = SubscriptionWatchdog()
            result = await service.check_subscriptions(db)
            db.commit()
            log_event(logger, logging.INFO, "subscription_watchdog_check", **result)

        except Exception as e:
            db.rollback()
            log_event(logger, logging.ERROR, "subscription_loop_error", error_type=type(e).__name__, error=str(e))

        finally:
            db.close()

        await asyncio.sleep(60 * 60 * 6)


async def background_telegram_delivery_loop():
    global telegram_delivery_loop_enabled

    await asyncio.sleep(15)
    worker = TelegramDeliveryWorker()

    while telegram_delivery_loop_enabled:
        db = SessionLocal()

        try:
            result = await worker.process_once(db, limit=25)
            db.commit()

            if result.get("processed", 0) > 0:
                log_event(logger, logging.INFO, "telegram_delivery_retry", **result)

        except Exception as e:
            db.rollback()
            log_event(logger, logging.ERROR, "telegram_delivery_loop_error", error_type=type(e).__name__, error=str(e))

        finally:
            db.close()

        await asyncio.sleep(30)


async def background_payment_reconciliation_loop():
    global payment_reconciliation_loop_enabled

    await asyncio.sleep(20)
    service = PaymentReconciliationService()

    while payment_reconciliation_loop_enabled:
        db = SessionLocal()

        try:
            result = service.reconcile_pending(db, audit_log=AuditLogService())
            db.commit()

            if result.get("expired", 0) > 0:
                log_event(logger, logging.INFO, "payment_reconciliation", **result)

        except Exception as e:
            db.rollback()
            log_event(logger, logging.ERROR, "payment_reconciliation_loop_error", error_type=type(e).__name__, error=str(e))

        finally:
            db.close()

        await asyncio.sleep(60 * 60)


async def background_egress_monitor_loop():
    """Непрерывный замер исходящей сети (#egress-monitor-2026-07-26).

    Статус-страница платформы отражает платформенные сервисы, а не egress
    конкретного инстанса, поэтому доказательства собираем сами — с контрольной
    группой хостов, чтобы отличить «лежит сеть инстанса» от «недоступны
    конкретно биржи». Замер блокирующий (DNS+TCP) → в потоке. Сбой монитора не
    влияет ни на что.
    """
    await asyncio.sleep(20)

    while True:
        try:
            if bool(getattr(settings, "EGRESS_MONITOR_ENABLED", True)):
                from services.egress_monitor import log_snapshot, probe_once

                snapshot = await asyncio.to_thread(probe_once)
                await asyncio.to_thread(log_snapshot, snapshot)
                if snapshot["verdict"] != "ok":
                    log_event(
                        logger, logging.WARNING, "egress_monitor_degraded",
                        verdict=snapshot["verdict"],
                        exchange_ok=f'{snapshot["exchange_ok"]}/{snapshot["exchange_total"]}',
                        control_ok=f'{snapshot["control_ok"]}/{snapshot["control_total"]}',
                    )
        except Exception as e:  # noqa: BLE001
            log_event(logger, logging.ERROR, "egress_monitor_error",
                      error_type=type(e).__name__, error=str(e))

        await asyncio.sleep(int(getattr(settings, "EGRESS_MONITOR_INTERVAL_SEC", 60)))


async def background_memory_log_loop():
    """Строка в лог о памяти раз в MEMORY_LOG_INTERVAL_SEC (#memory-probe-2026-09-16).

    Процесс, убитый ядром за превышение памяти, ничего не успевает записать; с
    этой строкой рост виден ДО падения, и по ней отличается утечка (плавный
    рост) от разового пика. Сбой замера не трогает ничего.
    """
    await asyncio.sleep(30)

    while True:
        try:
            from services.memory_probe import read_memory

            mem = read_memory()
            share = mem.get("container_used_share")
            warn_share = float(getattr(settings, "MEMORY_WARN_SHARE", 0.85))
            log_event(
                logger,
                logging.WARNING if (share is not None and share >= warn_share) else logging.INFO,
                "memory_usage",
                **mem,
            )
        except Exception as e:  # noqa: BLE001 — замер не имеет права мешать работе
            log_event(logger, logging.INFO, "memory_usage_probe_failed", error=str(e))

        await asyncio.sleep(max(60.0, float(getattr(settings, "MEMORY_LOG_INTERVAL_SEC", 600.0))))


def initialize_database_schema():
    if settings.should_auto_create_schema:
        Base.metadata.create_all(bind=engine)
        ensure_telegram_delivery_schema()
        return

    log_event(
        logger,
        logging.INFO,
        "database_schema_auto_create_skipped",
        app_env=settings.APP_ENV,
        db_auto_create_schema=settings.DB_AUTO_CREATE_SCHEMA,
    )


def bootstrap_billing_plans():
    db: Session = SessionLocal()

    try:
        BillingService().ensure_default_plans(db)
        db.commit()
    finally:
        db.close()


def bootstrap_owner_and_bot():
    """Владелец и строка бота: kill switch владельца живёт в bot.config_json и
    читается правилом перехода Дончиана в live."""
    db: Session = SessionLocal()

    try:
        owner = db.query(User).filter(User.email == settings.OWNER_EMAIL).first()

        if not owner:
            owner = User(
                email=settings.OWNER_EMAIL,
                password_hash=hash_password(settings.OWNER_PASSWORD),
                is_active=True,
            )
            db.add(owner)
            db.flush()

        bot = db.query(Bot).filter(
            Bot.user_id == owner.id,
            Bot.name == "Main Robot"
        ).first()

        if not bot:
            bot = Bot(
                user_id=owner.id,
                name="Main Robot",
                status="stopped",
                mode=settings.ROBOT_MODE,
                config_json={"symbols": settings.symbols},
            )
            db.add(bot)
        else:
            cfg = dict(bot.config_json or {})
            # .env — главный источник списка инструментов.
            cfg["symbols"] = settings.symbols
            bot.config_json = cfg
            bot.mode = settings.ROBOT_MODE

        db.commit()

    finally:
        db.close()


@asynccontextmanager
async def lifespan(app: FastAPI):
    global donchian_task, donchian_loop_enabled, subscription_task, subscription_loop_enabled
    global telegram_delivery_task, telegram_delivery_loop_enabled
    global payment_reconciliation_task, payment_reconciliation_loop_enabled, egress_monitor_task, memory_log_task

    initialize_database_schema()
    bootstrap_owner_and_bot()
    bootstrap_billing_plans()

    donchian_loop_enabled = True
    donchian_task = asyncio.create_task(background_donchian_loop())

    subscription_loop_enabled = True
    subscription_task = asyncio.create_task(background_subscription_loop())

    telegram_delivery_loop_enabled = True
    telegram_delivery_task = asyncio.create_task(background_telegram_delivery_loop())

    payment_reconciliation_loop_enabled = True
    payment_reconciliation_task = asyncio.create_task(background_payment_reconciliation_loop())

    egress_monitor_task = asyncio.create_task(background_egress_monitor_loop())
    memory_log_task = asyncio.create_task(background_memory_log_loop())

    yield

    donchian_loop_enabled = False
    subscription_loop_enabled = False
    telegram_delivery_loop_enabled = False
    payment_reconciliation_loop_enabled = False
    # незакрытые задачи держат event loop при остановке инстанса
    for task in (donchian_task, donchian_signals_task, subscription_task, telegram_delivery_task,
                 payment_reconciliation_task, egress_monitor_task, memory_log_task):
        if task:
            task.cancel()


app = FastAPI(title="Robot V1 API", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── Domain routers ───────────────────────────────────────────────────────────
app.include_router(analytics_router)
app.include_router(audit_router)
app.include_router(donchian_router)
app.include_router(payments_router)
app.include_router(reports_router)
app.include_router(subscribers_router)
app.include_router(system_router)
app.include_router(telegram_router)


@app.middleware("http")
async def request_context_middleware(request: Request, call_next):
    request_id = request.headers.get("X-Request-ID") or uuid4().hex
    started = time.perf_counter()

    try:
        response = await call_next(request)
    except Exception as exc:
        duration_ms = round((time.perf_counter() - started) * 1000, 2)
        log_event(
            logger,
            logging.ERROR,
            "request_error",
            request_id=request_id,
            method=request.method,
            path=request.url.path,
            duration_ms=duration_ms,
            error_type=type(exc).__name__,
            error=str(exc),
        )
        raise

    duration_ms = round((time.perf_counter() - started) * 1000, 2)
    response.headers["X-Request-ID"] = request_id
    log_event(
        logger,
        logging.INFO,
        "request_completed",
        request_id=request_id,
        method=request.method,
        path=request.url.path,
        status_code=response.status_code,
        duration_ms=duration_ms,
    )
    return response


# (#head-root-2026-07-19) Health-пингеры (Render/аптайм-мониторы) шлют HEAD /,
# а FastAPI для @app.get HEAD не добавляет → в логах шумело 405. GET+HEAD явно.
@app.api_route("/", methods=["GET", "HEAD"])
def root():
    return {
        "service": "Robot V1 API",
        "status": "ok",
        "mode": settings.ROBOT_MODE,
    }


@app.get("/health")
def health():
    return {
        "api": "ok",
        "env": settings.APP_ENV,
    }


@app.get("/live/preflight", dependencies=[Depends(require_owner_action)])
async def live_preflight():
    """Проверка счёта перед включением live (#live-preflight-2026-09-16): ключи,
    доступ, режим счёта, конверт капитала, рынки книг Дончиана, ручная торговля
    на символах робота, остатки прошлого live, kill switch, блокеры
    конфигурации и рубильники Дончиана. Только чтение, приватные запросы —
    только по этому вызову."""
    from services.live_preflight import LivePreflight

    def _run():
        db = SessionLocal()
        try:
            bot = db.query(Bot).filter(Bot.name == "Main Robot").first()
            return LivePreflight().run(db, bot)
        finally:
            db.close()

    return await asyncio.to_thread(_run)


_MODE_RANK = {"paper": 0, "off": 0, "dry_run": 1, "live": 2}


@app.get("/live/state", dependencies=[Depends(require_owner_action)])
def live_state():
    """Режим исполнения для баннера на каждой странице (#bury-cascade-2026-12-28).

    Деньгами торгует только Дончиан, поэтому режим — самый «денежный» среди
    книг в торговле: хоть одна книга в live → live; иначе хоть одна в dry_run →
    dry_run; иначе paper (баннер показывает его как PAPER). По каждой книге —
    настроенный и действующий режим и число блокеров перехода."""
    from services import donchian_engine as de
    from services import donchian_live as dl

    books, effective, configured = {}, "paper", "paper"
    for tf in de.active_timeframes():
        try:
            book = de.get_book(tf)
            conf = dl.configured_mode(tf)
            eff, blockers = dl.effective_mode(book)
        except Exception as e:  # noqa: BLE001 — баннер не падает из-за книги
            books[tf] = {"error": f"{type(e).__name__}: {e}"[:200]}
            continue
        books[tf] = {"configured_mode": conf, "effective_mode": eff, "blockers": len(blockers)}
        if _MODE_RANK.get(eff, 0) > _MODE_RANK.get(effective, 0):
            effective = eff
        if _MODE_RANK.get(conf, 0) > _MODE_RANK.get(configured, 0):
            configured = conf
    return {
        "engine": "donchian",
        "configured_mode": configured,
        "effective_mode": "off" if effective == "paper" else effective,
        "is_live": effective == "live",
        "books": books,
        "enable_live_orders": bool(getattr(settings, "DONCHIAN_LIVE_ENABLED", False)),
        "robot_mode": getattr(settings, "ROBOT_MODE", "paper"),
        "trading_mode": getattr(settings, "TRADING_MODE", "paper_trade"),
        "execution_market": "swap",
        "active_exchange": settings.active_exchange,
        "margin_mode": getattr(settings, "DONCHIAN_MARGIN_MODE", "isolated"),
        "max_leverage_cap": getattr(settings, "LIVE_MAX_LEVERAGE", 5.0),
    }


def _loop_state(enabled: bool, task) -> dict:
    return {"enabled": enabled, "task_created": task is not None,
            "task_done": task.done() if task else None}


@app.get("/system/health", dependencies=[Depends(require_owner_action)])
def system_health():
    from services.system_health import SystemHealthService

    db = SessionLocal()
    try:
        loops = {
            "donchian_loop": {**_loop_state(donchian_loop_enabled, donchian_task),
                              "timeframes": getattr(settings, "DONCHIAN_TIMEFRAMES", "")},
            "subscription_loop": _loop_state(subscription_loop_enabled, subscription_task),
            "telegram_delivery_loop": _loop_state(telegram_delivery_loop_enabled, telegram_delivery_task),
            "payment_reconciliation_loop": _loop_state(payment_reconciliation_loop_enabled,
                                                       payment_reconciliation_task),
            "egress_monitor_loop": _loop_state(True, egress_monitor_task),
            "memory_log_loop": _loop_state(True, memory_log_task),
        }
        out = SystemHealthService().summary(db, loops=loops)
        # (#okx-universe-2026-09-12) Какая вселенная действует и откуда взята.
        out["universe"] = {
            "exchange": settings.active_exchange,
            "source": settings.universe_source,
            "symbols": settings.symbols,
        }
        # (#memory-probe-2026-09-16) Память процесса и контейнера: лимит Render
        # считается по контейнеру, и перезапуск по нему в логах не виден.
        from services.memory_probe import read_memory

        out["memory"] = read_memory()
        return out
    finally:
        db.close()
