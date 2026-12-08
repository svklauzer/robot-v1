"use client";

// (#donchian-engine-2026-12-07) Дончиан 20/10 на дневках — бумажная книга.
// Пробой 20-дневного канала → вход по открытию следующего дня, стоп 2 ATR,
// выход — закрытие за 10-дневным каналом против позиции.

import { useEffect, useRef, useState } from "react";
import AppShell from "../../components/AppShell";
import { apiGet, apiPost } from "../../lib/api";
import { useVisiblePolling } from "../../lib/useVisiblePolling";
import { Power, RefreshCw, TrendingUp, X } from "lucide-react";

const REASON: Record<string, string> = {
  stop: "стоп",
  channel_exit: "выход по каналу",
  manual: "вручную",
};
const SIDE: Record<string, string> = { long: "Лонг", short: "Шорт" };

export default function DonchianPage() {
  const [state, setState] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const loadingRef = useRef(false);

  async function load() {
    if (loadingRef.current) return;
    loadingRef.current = true;
    try {
      setState(await apiGet("/donchian/state"));
      setErr(null);
    } catch (e: any) {
      setErr(e?.message || String(e));
    } finally {
      loadingRef.current = false;
    }
  }

  useEffect(() => {
    load();
  }, []);
  useVisiblePolling(load, 15000, { immediate: false });

  async function run(fn: () => Promise<any>) {
    setBusy(true);
    try {
      await fn();
      setErr(null);
      await load();
    } catch (e: any) {
      setErr(e?.message || String(e));
    } finally {
      setBusy(false);
    }
  }

  const toggleAuto = () =>
    run(async () => {
      const next = !state?.auto;
      const msg = next
        ? "Включить новые входы? Движок будет открывать позиции по пробою 20-дневного канала на всех символах. Бумага."
        : "Выключить новые входы? Открытые позиции ведутся до стопа или выхода по каналу.";
      if (!window.confirm(msg)) return;
      await apiPost("/donchian/auto", { enabled: next });
    });

  const closePos = (sym: string) =>
    run(async () => {
      if (!window.confirm(`Закрыть позицию ${sym} по рынку (бумага)?`)) return;
      await apiPost(`/donchian/positions/${encodeURIComponent(sym)}/close`);
    });

  const eq = state?.equity || {};
  const rule = state?.rule || {};
  const positions: any[] = state?.positions || [];
  const history: any[] = state?.history || [];
  const totals = state?.totals || {};
  const watch: Record<string, any> = state?.watch || {};
  const watchRows = Object.entries(watch).sort((a, b) => a[0].localeCompare(b[0]));

  return (
    <AppShell>
      <header className="flex flex-col gap-4 md:flex-row md:items-center md:justify-between">
        <div>
          <h1 className="flex items-center gap-3 text-3xl font-bold text-emerald-300">
            <TrendingUp /> Дончиан
          </h1>
          <p className="mt-1 max-w-3xl text-sm text-emerald-100/60">
            Пробой {rule.entry_n ?? 20}-дневного канала — вход по открытию следующего дня, стоп {rule.stop_atr ?? 2} ATR, выход —
            закрытие за {rule.exit_n ?? 10}-дневным каналом против позиции. Риск {rule.risk_pct ?? "—"}% на сделку, стороны:{" "}
            {(rule.sides || []).map((s: string) => SIDE[s] || s).join(" и ") || "—"}. Своя бумажная книга, реальных ордеров нет.
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <button onClick={load} className="flex items-center gap-2 rounded-xl bg-emerald-900 px-4 py-2 text-sm font-semibold hover:bg-emerald-800">
            <RefreshCw size={16} /> Обновить
          </button>
          <button
            onClick={toggleAuto}
            disabled={busy || !state}
            className={
              "flex items-center gap-2 rounded-xl px-4 py-2 text-sm font-bold disabled:opacity-50 " +
              (state?.auto ? "bg-red-500 text-slate-950 hover:bg-red-400" : "bg-emerald-500 text-slate-950 hover:bg-emerald-400")
            }
          >
            <Power size={16} /> {state?.auto ? "Выключить входы" : "Включить входы"}
          </button>
        </div>
      </header>

      {err && <div className="rounded-xl border border-red-900 bg-red-950/30 px-4 py-2 text-sm text-red-200">{err}</div>}

      <div className="rounded-2xl border border-amber-900/60 bg-amber-950/20 p-4 text-sm text-amber-100/90">
        Проверено 07.12 на 6.5 годах (2020–2026, 15 монет): правило лучше случайного входа на +0.52R / +0.45R за сделку в обеих
        половинах истории. При риске 2% в бэктесте около 90% в год, но просадка до −77% и до двух лет без нового максимума.
        Прибыльна примерно треть сделок; весь итог дают редкие длинные тренды. Фильтры боковика (SMA200, ADX, объём) проверены и
        отвергнуты: они отсекали лучшие сделки.
      </div>

      <section className="grid grid-cols-2 gap-4 md:grid-cols-3 xl:grid-cols-6">
        <Card title="Новые входы" value={state?.auto ? "ВКЛ" : "ВЫКЛ"} tone={state?.auto ? "good" : "warn"} sub={state?.enabled === false ? "движок выключен в конфиге" : ""} />
        <Card title="Капитал книги" value={`${fmt(eq.current)} USDT`} sub={`старт ${fmt(eq.start)} · ${fmtPct(eq.return_pct)}`} tone={tone(eq.return_pct)} />
        <Card title="Реализовано" value={`${fmt(eq.realized)} USDT`} tone={tone(eq.realized)} sub={`funding ${fmt(eq.funding_paid)}`} />
        <Card title="Нереализовано" value={`${fmt(eq.unrealized)} USDT`} tone={tone(eq.unrealized)} />
        <Card title="Открыто позиций" value={positions.length} sub={`номинал/капитал ${fmt(eq.notional_to_equity)}×`} />
        <Card title="Закрыто сделок" value={totals.closed ?? 0} sub={`в плюсе ${totals.wins ?? 0} · ср. ${fmt(totals.avg_r)}R · Σ ${fmt(totals.sum_r)}R`} tone={tone(totals.sum_r)} />
        {/* (#donchian-universe-2026-12-08) Исходные 15 и расширение считаются отдельно */}
        {state?.by_group ? (
          <Card
            title="Группы символов"
            value={`${state.by_group.base?.closed ?? 0} / ${state.by_group.ext?.closed ?? 0}`}
            sub={`исходные Σ ${fmt(state.by_group.base?.sum_r)}R · расширение Σ ${fmt(state.by_group.ext?.sum_r)}R`}
            tone={tone(state.by_group.ext?.sum_r)}
          />
        ) : null}
      </section>

      <section className="rounded-2xl border border-emerald-900 bg-black/30 p-5">
        <h2 className="mb-3 text-sm font-semibold uppercase tracking-wide text-emerald-100/50">Открытые позиции</h2>
        {positions.length === 0 ? (
          <div className="text-sm text-emerald-100/50">Нет открытых позиций — ждём пробоя канала.</div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="text-left text-emerald-100/50">
                <tr>
                  <th className="py-2 pr-3">Символ</th>
                  <th className="pr-3">Сторона</th>
                  <th className="pr-3">Вход</th>
                  <th className="pr-3">Цена</th>
                  <th className="pr-3">Стоп</th>
                  <th className="pr-3">Выход по каналу</th>
                  <th className="pr-3">Номинал</th>
                  <th className="pr-3">Итог</th>
                  <th className="pr-3">R</th>
                  <th className="pr-3">Открыта</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {positions.map((p) => (
                  <tr key={p.symbol} className="border-t border-emerald-950/60">
                    <td className="py-2 pr-3 font-semibold text-emerald-200">{p.symbol}</td>
                    <td className={"pr-3 " + (p.side === "long" ? "text-emerald-300" : "text-red-300")}>{SIDE[p.side] || p.side}</td>
                    <td className="pr-3">{fmtPx(p.entry)}</td>
                    <td className="pr-3">{fmtPx(p.mark)}</td>
                    <td className="pr-3">
                      {fmtPx(p.stop)} <span className="text-emerald-100/40">({fmt(p.stop_pct)}%)</span>
                    </td>
                    <td className="pr-3">{fmtPx(p.channel_exit_level)}</td>
                    <td className="pr-3">{fmt(p.notional)}</td>
                    <td className={"pr-3 " + toneCls(p.unrealized_usdt)}>{fmt(p.unrealized_usdt)}</td>
                    <td className={"pr-3 " + toneCls(p.r_open)}>{fmt(p.r_open)}</td>
                    <td className="pr-3 text-emerald-100/60">{fmtDate(p.opened_at)}</td>
                    <td>
                      <button onClick={() => closePos(p.symbol)} disabled={busy} className="rounded-lg p-1 text-red-300 hover:bg-red-950/50 disabled:opacity-50" title="Закрыть вручную">
                        <X size={16} />
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="rounded-2xl border border-emerald-900 bg-black/30 p-5">
        <h2 className="mb-1 text-sm font-semibold uppercase tracking-wide text-emerald-100/50">Уровни на следующий день</h2>
        <p className="mb-3 text-xs text-emerald-100/40">
          Закрытие дня выше «пробоя вверх» — лонг, ниже «пробоя вниз» — шорт. Каналы пересчитываются после закрытия каждого дня.
        </p>
        {watchRows.length === 0 ? (
          <div className="text-sm text-emerald-100/50">Уровни появятся после первого закрытого дня.</div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="text-left text-emerald-100/50">
                <tr>
                  <th className="py-2 pr-3">Символ</th>
                  <th className="pr-3">Закрытие</th>
                  <th className="pr-3">Пробой вверх</th>
                  <th className="pr-3">До пробоя</th>
                  <th className="pr-3">Пробой вниз</th>
                  <th className="pr-3">До пробоя</th>
                  <th className="pr-3">ATR</th>
                  <th className="pr-3">Сигнал дня</th>
                </tr>
              </thead>
              <tbody>
                {watchRows.map(([sym, w]) => (
                  <tr key={sym} className="border-t border-emerald-950/60">
                    <td className="py-2 pr-3 font-semibold text-emerald-200">{sym}</td>
                    <td className="pr-3">{fmtPx(w.close)}</td>
                    <td className="pr-3">{fmtPx(w.next_entry_high)}</td>
                    <td className="pr-3 text-emerald-100/60">{fmtPct(dist(w.close, w.next_entry_high))}</td>
                    <td className="pr-3">{fmtPx(w.next_entry_low)}</td>
                    <td className="pr-3 text-emerald-100/60">{fmtPct(dist(w.close, w.next_entry_low))}</td>
                    <td className="pr-3">{fmtPx(w.atr)}</td>
                    <td className={"pr-3 " + (w.breakout === "long" ? "text-emerald-300" : w.breakout === "short" ? "text-red-300" : "text-emerald-100/40")}>
                      {w.breakout ? SIDE[w.breakout] : "—"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="rounded-2xl border border-emerald-900 bg-black/30 p-5">
        <h2 className="mb-3 text-sm font-semibold uppercase tracking-wide text-emerald-100/50">История сделок</h2>
        {history.length === 0 ? (
          <div className="text-sm text-emerald-100/50">Закрытых сделок пока нет.</div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="text-left text-emerald-100/50">
                <tr>
                  <th className="py-2 pr-3">Символ</th>
                  <th className="pr-3">Сторона</th>
                  <th className="pr-3">Вход</th>
                  <th className="pr-3">Выход</th>
                  <th className="pr-3">Причина</th>
                  <th className="pr-3">Итог</th>
                  <th className="pr-3">R</th>
                  <th className="pr-3">Открыта</th>
                  <th className="pr-3">Закрыта</th>
                </tr>
              </thead>
              <tbody>
                {history.map((h, i) => (
                  <tr key={`${h.symbol}-${h.closed_at}-${i}`} className="border-t border-emerald-950/60">
                    <td className="py-2 pr-3 font-semibold text-emerald-200">{h.symbol}</td>
                    <td className={"pr-3 " + (h.side === "long" ? "text-emerald-300" : "text-red-300")}>{SIDE[h.side] || h.side}</td>
                    <td className="pr-3">{fmtPx(h.entry)}</td>
                    <td className="pr-3">{fmtPx(h.exit)}</td>
                    <td className="pr-3 text-emerald-100/70">{REASON[h.reason] || h.reason}</td>
                    <td className={"pr-3 " + toneCls(h.pnl_usdt)}>{fmt(h.pnl_usdt)}</td>
                    <td className={"pr-3 " + toneCls(h.r)}>{fmt(h.r)}</td>
                    <td className="pr-3 text-emerald-100/60">{fmtDate(h.opened_at)}</td>
                    <td className="pr-3 text-emerald-100/60">{fmtDate(h.closed_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </AppShell>
  );
}

function Card({ title, value, sub, tone = "default" }: { title: string; value: any; sub?: string; tone?: "default" | "good" | "warn" | "bad" }) {
  const cls = tone === "bad" ? "text-red-300" : tone === "warn" ? "text-yellow-300" : tone === "good" ? "text-emerald-300" : "text-emerald-200";
  return (
    <div className="rounded-2xl border border-emerald-900 bg-black/30 p-5">
      <div className="text-sm text-emerald-100/60">{title}</div>
      <div className={`mt-2 text-2xl font-bold ${cls}`}>{value}</div>
      {sub && <div className="mt-1 text-xs text-emerald-100/50">{sub}</div>}
    </div>
  );
}

function fmt(v: any, d = 2) {
  const n = Number(v);
  if (v === null || v === undefined || !Number.isFinite(n)) return "—";
  return n.toFixed(d);
}

function fmtPx(v: any) {
  const n = Number(v);
  if (v === null || v === undefined || !Number.isFinite(n)) return "—";
  const a = Math.abs(n);
  return n.toFixed(a >= 1000 ? 1 : a >= 1 ? 4 : 6);
}

function fmtPct(v: any) {
  const n = Number(v);
  if (v === null || v === undefined || !Number.isFinite(n)) return "—";
  return `${n > 0 ? "+" : ""}${n.toFixed(2)}%`;
}

function dist(from: any, to: any) {
  const a = Number(from);
  const b = Number(to);
  if (!Number.isFinite(a) || !Number.isFinite(b) || a === 0) return null;
  return ((b - a) / a) * 100;
}

function fmtDate(v: any) {
  if (!v) return "—";
  const d = new Date(v);
  if (Number.isNaN(d.getTime())) return "—";
  return d.toLocaleString("ru-RU", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
}

function tone(v: any): "good" | "bad" | "default" {
  const n = Number(v);
  return !Number.isFinite(n) || n === 0 ? "default" : n > 0 ? "good" : "bad";
}

function toneCls(v: any) {
  const n = Number(v);
  return !Number.isFinite(n) ? "" : n >= 0 ? "text-emerald-300" : "text-red-300";
}
