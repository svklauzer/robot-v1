"""Отчёты по сделкам Дончиана и журнал сигналов в каналах
(#donchian-signals-2026-12-28). Отправка отвечает тем, что реально ушло:
"sent" — все адресаты приняли, "skipped" — канал не задан, "failed" — сбой
(сообщение в журнале доставки, повтор — воркером)."""
from fastapi import APIRouter, Depends

from core.db import SessionLocal
from core.security import require_owner_action
from services.report_service import ReportService

router = APIRouter(prefix="/reports", tags=["reports"])


def _status(stats: dict) -> str:
    results = list((stats.get("delivery") or {}).values())
    if results and all(r.get("ok") for r in results):
        return "sent"
    if results and all(r.get("skipped") for r in results if not r.get("ok")):
        return "skipped" if not any(r.get("ok") for r in results) else "partial"
    return "failed"


@router.get("/summary", dependencies=[Depends(require_owner_action)])
def report_summary(hours: int = 24):
    db = SessionLocal()
    try:
        return ReportService().collect_stats(db, hours)
    finally:
        db.close()


@router.get("/signals", dependencies=[Depends(require_owner_action)])
def report_signals(limit: int = 100):
    """Что и когда ушло в каналы: статус сверки и последние события."""
    from services import donchian_signals as ds

    return {"status": ds.status(), "events": ds.recent_events(min(max(int(limit), 1), 300))}


async def _send(kind: str, hours: int) -> dict:
    db = SessionLocal()
    try:
        service = ReportService()
        stats = await getattr(service, f"send_{kind}")(db, hours)
        return {"status": _status(stats), "delivery": stats.get("delivery"), "stats": stats}
    finally:
        db.close()


@router.post("/send-owner", dependencies=[Depends(require_owner_action)])
async def send_owner_report(hours: int = 24):
    return await _send("owner_report", hours)


@router.post("/send-free", dependencies=[Depends(require_owner_action)])
async def send_free_report(hours: int = 24):
    return await _send("free_report", hours)


@router.post("/send-vip", dependencies=[Depends(require_owner_action)])
async def send_vip_report(hours: int = 24):
    return await _send("vip_report", hours)


@router.post("/send-all", dependencies=[Depends(require_owner_action)])
async def send_all_reports(hours: int = 24):
    return await _send("all_reports", hours)
