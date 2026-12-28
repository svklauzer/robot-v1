"""Отчёты по сделкам Дончиана: владельцу, в VIP и в FREE
(#donchian-signals-2026-12-28).

Раньше отчёт считал сигналы каскада (таблица signals: винрейт, % результата,
класс сигнала). Каскад удалён 28.12; источник теперь — архив закрытых сделок
книг (donchian_trades, строка на сделку) и открытые позиции книг.

* Владелец — все сделки окна, по таймфреймам; live отдельно — реальные USDT
  и издержки. Бумажный PnL в долларах с live не складывается: это разные
  счета.
* VIP и FREE — только сделки, вход которых ушёл в каналы (открыты после since
  реестра сигналов, services/donchian_signals.py): входов более ранних сделок
  подписчики не видели.
* Мерило — R: результат к исходному риску сделки, с издержками и funding.
  Винрейт трендовой системы низкий по построению, поэтому рядом с ним всегда
  сумма и средняя R.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from models.donchian_trade import DonchianTrade
from services import donchian_signals as ds
from services.telegram_router import TelegramRouter, vip_cta

MAX_HOURS = 24 * 90
_TF_ORDER = ("1w", "1d", "4h", "1h", "15m", "5m")


def _num(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def trade_view(row: DonchianTrade) -> dict:
    rec = dict(row.record or {})
    side = rec.get("side") or row.side
    r = _num(rec.get("r", row.r))
    pct = ds.move_pct(side, rec.get("entry"), rec.get("exit"))
    opened = rec.get("opened_at") or row.opened_at
    reason = rec.get("reason") or row.reason
    return {"id": row.id, "tf": row.tf, "symbol": row.symbol, "side": side, "mode": row.mode,
            "entry": _num(rec.get("entry")), "exit": _num(rec.get("exit")), "stop": _num(rec.get("stop")),
            "r": r, "result_pct": round(pct, 2) if pct is not None else None,
            "pnl_usdt": _num(rec.get("pnl_usdt", row.pnl_usdt)), "cost_usdt": _num(rec.get("cost_usdt")),
            "reason": reason, "reason_label": ds.reason_label(reason),
            "opened_at": opened, "closed_at": row.closed_at, "hold": ds.hold_text(opened, row.closed_at)}


def aggregate(trades: list[dict]) -> dict:
    rs = [t["r"] for t in trades if t.get("r") is not None]
    wins = sum(1 for x in rs if x > 0)
    return {"closed": len(trades), "wins": wins, "losses": len(rs) - wins,
            "winrate": round(wins / len(rs) * 100.0, 1) if rs else 0.0,
            "sum_r": round(sum(rs), 2), "avg_r": round(sum(rs) / len(rs), 3) if rs else None}


def live_totals(trades: list[dict]) -> dict:
    live = [t for t in trades if t.get("mode") == "live"]
    return {"closed": len(live),
            "pnl_usdt": round(sum(t.get("pnl_usdt") or 0.0 for t in live), 4),
            "costs_usdt": round(sum(t.get("cost_usdt") or 0.0 for t in live), 4)}


def _short(t: dict | None) -> str:
    if not t:
        return "—"
    return f"{t['symbol']} {t['tf']} {str(t['side']).upper()} {ds.fmt_r(t.get('r'))}"


def _since_text(iso) -> str:
    d = ds._parse(iso)
    return d.strftime("%d.%m %H:%M UTC") if d else "—"


class ReportService:
    def __init__(self):
        self.telegram = TelegramRouter()

    def collect_stats(self, db: Session, hours: int = 24) -> dict:
        hours = max(1, min(int(hours or 24), MAX_HOURS))
        since = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
        rows = (db.query(DonchianTrade)
                .filter(DonchianTrade.closed_at >= since)
                .order_by(DonchianTrade.id.asc())
                .all())
        trades = [trade_view(r) for r in rows]
        state = ds._safe_state()
        pub_since = (state or {}).get("since")
        public = [t for t in trades if pub_since and str(t.get("opened_at") or "") >= str(pub_since)]
        rated = [t for t in trades if t.get("r") is not None]
        tfs = sorted({t["tf"] for t in trades}, key=lambda x: _TF_ORDER.index(x) if x in _TF_ORDER else 99)
        return {
            "hours": hours,
            "window_since": since,
            **aggregate(trades),
            "by_tf": {tf: aggregate([t for t in trades if t["tf"] == tf]) for tf in tfs},
            "live": live_totals(trades),
            "best": max(rated, key=lambda t: t["r"]) if rated else None,
            "worst": min(rated, key=lambda t: t["r"]) if rated else None,
            "trades": list(reversed(trades))[:100],
            "open_positions": ds.open_positions(state),
            "public": {"since": pub_since, **aggregate(public), "trades": list(reversed(public))[:30]},
            "signals": ds.status(state),
        }

    async def _stats(self, db: Session, hours: int) -> dict:
        # снимок книг ждёт замок движка, а тик держит его на сетевых запросах —
        # не в event loop
        return await asyncio.to_thread(self.collect_stats, db, hours)

    async def _owner(self, stats: dict) -> dict:
        res = await self.telegram.owner_alert("DAILY ROBOT REPORT", self._owner_report_text(stats))
        return res if isinstance(res, dict) else {"ok": False, "error": "no_result"}

    async def send_owner_report(self, db: Session, hours: int = 24):
        stats = await self._stats(db, hours)
        stats["delivery"] = {"owner": await self._owner(stats)}
        return stats

    async def send_free_report(self, db: Session, hours: int = 24):
        stats = await self._stats(db, hours)
        stats["delivery"] = {"free": await self.telegram.publish_free(self._free_report_text(stats), "free_report")}
        return stats

    async def send_vip_report(self, db: Session, hours: int = 24):
        stats = await self._stats(db, hours)
        stats["delivery"] = {"vip": await self.telegram.publish_vip(self._vip_report_text(stats), "vip_report")}
        return stats

    async def send_all_reports(self, db: Session, hours: int = 24):
        stats = await self._stats(db, hours)
        stats["delivery"] = {
            "owner": await self._owner(stats),
            "free": await self.telegram.publish_free(self._free_report_text(stats), "free_report"),
            "vip": await self.telegram.publish_vip(self._vip_report_text(stats), "vip_report"),
        }
        return stats

    # ── тексты ───────────────────────────────────────────────────────────────
    def _owner_report_text(self, s: dict) -> str:
        lines = [f"📈 Дончиан за {s['hours']}ч", ""]
        if s["closed"]:
            lines.append(f"Закрыто: {s['closed']} · в плюс {s['wins']} · винрейт {s['winrate']:g}%")
            lines.append(f"Сумма: {ds.fmt_r(s['sum_r'])} · средняя {ds.fmt_r(s['avg_r'])}")
            lines.append("По ТФ: " + " · ".join(f"{tf} {v['closed']} ({ds.fmt_r(v['sum_r'])})"
                                                for tf, v in s["by_tf"].items()))
            lines.append(f"Лучшая: {_short(s['best'])}")
            if s["worst"] and s["worst"] is not s["best"]:
                lines.append(f"Худшая: {_short(s['worst'])}")
        else:
            lines.append("Закрытых сделок нет.")
        live = s["live"]
        if live["closed"]:
            lines.append(f"Live: {live['pnl_usdt']:+.2f} USDT за {live['closed']} сд., "
                         f"издержки {live['costs_usdt']:.2f} USDT")
        opens = s["open_positions"]
        lines.append(f"Открыто сейчас: {len(opens)} (live {sum(1 for p in opens if p.get('mode') == 'live')})")
        sig, pub = s["signals"], s["public"]
        if sig["enabled"] and sig["vip_configured"]:
            c = sig["counters"]
            lines.append(f"Каналы с {_since_text(sig['since'])}: входов {c.get('entry', 0)}, "
                         f"выходов {c.get('exit', 0)}, стопов {c.get('stop', 0)}; "
                         f"за {s['hours']}ч закрыто {pub['closed']} ({ds.fmt_r(pub['sum_r'])})")
        else:
            why = "выключены (DONCHIAN_SIGNALS_ENABLED)" if not sig["enabled"] else "не задан VIP-канал"
            lines.append(f"Каналы: сигналы не уходят — {why}")
        return "\n".join(lines)

    def _vip_report_text(self, s: dict) -> str:
        pub = s["public"]
        lines = [f"📊 VIP · итоги сигналов за {s['hours']}ч", ""]
        if pub["closed"]:
            lines.append(f"Закрыто: {pub['closed']} · в плюс {pub['wins']} · сумма {ds.fmt_r(pub['sum_r'])}")
            for t in pub["trades"][:15]:
                lines.append(f"• {t['symbol']} {t['tf']} {str(t['side']).upper()}: {ds.fmt_r(t['r'])} "
                             f"({ds.fmt_pct(t['result_pct'])}) — {t['reason_label']}")
        else:
            lines.append("Закрытых сигналов за период нет.")
        opens = [p for p in s["open_positions"] if p.get("announced")]
        lines.append("")
        if opens:
            lines.append("Открытые позиции:")
            for p in opens[:20]:
                lines.append(f"• {p['symbol']} {p['tf']} {str(p['side']).upper()} — вход {ds.fmt_px(p['entry'])}, "
                             f"стоп {ds.fmt_px(p['stop'])}")
        else:
            lines.append("Открытых позиций нет.")
        lines += ["", "R — результат к риску сделки: стоп — это −1R.", ds.DISCLAIMER]
        return "\n".join(lines)

    def _free_report_text(self, s: dict) -> str:
        pub = s["public"]
        opens = sum(1 for p in s["open_positions"] if p.get("announced"))
        lines = [f"📊 Итоги сигналов Finmt за {s['hours']}ч", ""]
        if pub["closed"]:
            lines.append(f"Закрыто: {pub['closed']} · в плюс {pub['wins']} · сумма {ds.fmt_r(pub['sum_r'])}")
        else:
            lines.append("Закрытых сигналов за период нет.")
        lines.append(f"Открыто сейчас: {opens}")
        lines += ["", "R — результат к риску сделки: стоп — это −1R.",
                  vip_cta("👉 Полные сигналы и сопровождение — в VIP")]
        return "\n".join(lines)
