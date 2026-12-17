"use client";

// (#grid-v2-2026-12-05) Сетка v2 — OKX-подобная: диапазон, N ячеек, каждая
// покупка закрывается продажей на соседнем уровне. Бумага. Старая корзина
// с усреднением — на /grid/legacy.

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import AppShell from "../../components/AppShell";
import { apiGet, apiPost } from "../../lib/api";
import { useVisiblePolling } from "../../lib/useVisiblePolling";
import { FlaskConical, Grid3x3, Play, Power, RefreshCw, Square, Wand2 } from "lucide-react";

type Spec = {
  lower: number;
  upper: number;
  grids: number;
  mode: string;
  spacing: string;
  investment: number;
  leverage: number;
  stop_lower: number | null;
  stop_upper: number | null;
  step_pct?: number;
  profit_per_grid_pct?: number;
};

const MODE_LABEL: Record<string, string> = { neutral: "Нейтральная", long: "Лонг", short: "Шорт" };
const STOP_LABEL: Record<string, string> = {
  stop_lower: "стоп снизу",
  stop_upper: "стоп сверху",
  liquidated: "ликвидация",
  horizon: "перецентровка",
  manual: "вручную",
};

export default function GridV2Page() {
  const [state, setState] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const loadingRef = useRef(false);

  // форма нового бота
  const [symbol, setSymbol] = useState("BTC/USDT");
  const [mode, setMode] = useState("neutral");
  const [leverage, setLeverage] = useState(1);
  const [investment, setInvestment] = useState(50);
  const [spec, setSpec] = useState<Spec | null>(null);
  const [price, setPrice] = useState<number | null>(null);
  // (#grid-v2-hardening-2026-12-17) разбор размера: бюджет конверта, ячейка, минимум биржи
  const [sizing, setSizing] = useState<any>(null);

  // бэктест
  const [bt, setBt] = useState<any>(null);
  const [btBusy, setBtBusy] = useState(false);

  async function load() {
    if (loadingRef.current) return;
    loadingRef.current = true;
    try {
      const s = await apiGet("/grid/v2/state");
      setState(s);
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
  useVisiblePolling(load, 10000, { immediate: false });

  useEffect(() => {
    const d = state?.defaults;
    if (d && spec === null) {
      setLeverage(Number(d.leverage) || 1);
      setInvestment(Number(d.investment) || 50);
    }
    if (state?.symbols?.length && !state.symbols.includes(symbol)) setSymbol(state.symbols[0]);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [state]);

  async function run(fn: () => Promise<any>) {
    setBusy(true);
    try {
      await fn();
      setErr(null);
    } catch (e: any) {
      setErr(e?.message || String(e));
    } finally {
      setBusy(false);
    }
  }

  const preview = () =>
    run(async () => {
      const q = new URLSearchParams({ symbol, mode, leverage: String(leverage), investment: String(investment) });
      const p = await apiGet(`/grid/v2/preview?${q}`);
      setSpec(p.spec);
      setPrice(p.price);
      setSizing(p.sizing || null);
    });

  const create = () =>
    run(async () => {
      if (!spec) return;
      const msg = `Запустить ${MODE_LABEL[spec.mode] || spec.mode} сетку ${symbol}: ${fmt(spec.lower)}–${fmt(spec.upper)}, ${spec.grids} сеток, плечо ${spec.leverage}×, маржа ${spec.investment} USDT (бумага)?`;
      if (!window.confirm(msg)) return;
      await apiPost("/grid/v2/bots", { symbol, spec: { ...spec, mode, leverage, investment } });
      setSpec(null);
      await load();
    });

  const stopBot = (id: string, sym: string) =>
    run(async () => {
      if (!window.confirm(`Остановить сетку ${sym} и закрыть позицию по рынку?`)) return;
      await apiPost(`/grid/v2/bots/${id}/stop`);
      await load();
    });

  const toggleAuto = () =>
    run(async () => {
      const next = !state?.auto;
      const msg = next
        ? `Включить авто-режим? Движок сам откроет ${MODE_LABEL[state?.defaults?.mode] || ""} сетку на каждом символе (${(state?.symbols || []).join(", ")}) по авто-параметрам и будет перецентровывать её каждые ${state?.defaults?.restart_hours} ч. Бумага.`
        : "Выключить авто-режим? Открытые сетки продолжат работать до стопа или ручной остановки.";
      if (!window.confirm(msg)) return;
      await apiPost("/grid/v2/auto", { enabled: next });
      await load();
    });

  async function backtest() {
    setBtBusy(true);
    try {
      const q = new URLSearchParams({ symbol, mode, leverage: String(leverage), days: "60" });
      setBt({ ...(await apiGet(`/grid/v2/backtest?${q}`)), _key: `${symbol} · ${MODE_LABEL[mode]} · ${leverage}×` });
      setErr(null);
    } catch (e: any) {
      setErr(e?.message || String(e));
    } finally {
      setBtBusy(false);
    }
  }

  const bots: any[] = state?.bots || [];
  const history: any[] = state?.history || [];
  const totals = state?.totals || {};

  return (
    <AppShell>
      <header className="flex flex-col gap-4 md:flex-row md:items-center md:justify-between">
        <div>
          <h1 className="flex items-center gap-3 text-3xl font-bold text-emerald-300">
            <Grid3x3 /> Сетка
          </h1>
          <p className="mt-1 max-w-3xl text-sm text-emerald-100/60">
            Как контрактная сетка OKX: диапазон делится на ячейки, каждая покупка закрывается продажей на соседнем уровне
            (в шорт-ячейках — наоборот). Выход цены за край — стоп и пауза. Бумага, реальных ордеров нет.{" "}
            <Link href="/grid/legacy" className="underline decoration-dotted hover:text-emerald-200">
              Старая сетка
            </Link>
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
            <Power size={16} /> {state?.auto ? "Выключить авто" : "Включить авто"}
          </button>
        </div>
      </header>

      {err && <div className="rounded-xl border border-red-900 bg-red-950/30 px-4 py-2 text-sm text-red-200">{err}</div>}

      <div className="rounded-2xl border border-amber-900/60 bg-amber-950/20 p-4 text-sm text-amber-100/90">
        Бэктест 05.12 (60 дней, BTC/ETH/SOL, перезапуск каждые 48 ч): если вычесть ход цены, собственный доход сетки около нуля
        во всех режимах, и ни один из 27 наборов параметров не сохранил плюс во второй половине. Плюс шорт-сетки за этот
        период объясняется падением рынка. Поэтому сетка работает только на бумаге и копит статистику.
      </div>

      <section className="grid grid-cols-2 gap-4 md:grid-cols-3 xl:grid-cols-6">
        <Card title="Авто-режим" value={state?.auto ? "ВКЛ" : "ВЫКЛ"} tone={state?.auto ? "good" : "warn"} sub={state ? `${MODE_LABEL[state.defaults?.mode] || ""} · ${state.defaults?.leverage}×` : ""} />
        <Card title="Работает сеток" value={bots.length} />
        <Card title="Нереализ. итог" value={`${fmt(totals.open_unrealized_usdt)} USDT`} tone={tone(totals.open_unrealized_usdt)} />
        <Card title="Закрыто сеток" value={totals.closed ?? 0} sub={`в плюсе ${totals.wins ?? 0}`} />
        <Card title="Реализ. итог" value={`${fmt(totals.realized_usdt)} USDT`} tone={tone(totals.realized_usdt)} />
        <Card
          title="Бюджет на символ"
          value={`${fmt(state?.budget?.budget_usdt, 2)} USDT`}
          sub={`конверт ${fmt(state?.budget?.envelope_usdt, 2)} (${state?.budget?.share_pct ?? "—"}%) · занято ${fmt(state?.budget?.used_usdt, 2)} · потолок ${fmt(state?.defaults?.investment_cap, 0)}`}
        />
      </section>

      {/* Новая сетка */}
      <section className="rounded-2xl border border-emerald-900 bg-black/30 p-5">
        <h2 className="mb-4 text-sm font-semibold uppercase tracking-wide text-emerald-100/50">Новая сетка</h2>
        <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
          <Field label="Символ">
            <select value={symbol} onChange={(e) => { setSymbol(e.target.value); setSpec(null); }} className={inputCls}>
              {(state?.symbols || [symbol]).map((s: string) => (
                <option key={s}>{s}</option>
              ))}
            </select>
          </Field>
          <Field label="Режим">
            <select value={mode} onChange={(e) => { setMode(e.target.value); setSpec(null); }} className={inputCls}>
              {Object.entries(MODE_LABEL).map(([k, v]) => (
                <option key={k} value={k}>{v}</option>
              ))}
            </select>
          </Field>
          <Field label="Плечо">
            <input type="number" min={1} max={20} step={1} value={leverage} onChange={(e) => setLeverage(Number(e.target.value) || 1)} className={inputCls} />
          </Field>
          <Field label="Маржа, USDT">
            <input type="number" min={5} step={5} value={investment} onChange={(e) => setInvestment(Number(e.target.value) || 0)} className={inputCls} />
          </Field>
        </div>

        <div className="mt-4 flex flex-wrap gap-2">
          <button onClick={preview} disabled={busy} className="flex items-center gap-2 rounded-xl bg-cyan-800 px-4 py-2 text-sm font-semibold hover:bg-cyan-700 disabled:opacity-40">
            <Wand2 size={16} /> Авто-параметры
          </button>
          <button onClick={backtest} disabled={btBusy} className="flex items-center gap-2 rounded-xl bg-slate-800 px-4 py-2 text-sm font-semibold hover:bg-slate-700 disabled:opacity-40">
            <FlaskConical size={16} /> {btBusy ? "Считаю 60 дней…" : "Бэктест 60 дней"}
          </button>
        </div>

        {spec && (
          <div className="mt-5 grid gap-4 lg:grid-cols-[1fr_220px]">
            <div>
              <div className="grid grid-cols-2 gap-3 md:grid-cols-3">
                <Field label="Нижняя граница">
                  <input type="number" value={round(spec.lower)} onChange={(e) => setSpec({ ...spec, lower: Number(e.target.value) })} className={inputCls} />
                </Field>
                <Field label="Верхняя граница">
                  <input type="number" value={round(spec.upper)} onChange={(e) => setSpec({ ...spec, upper: Number(e.target.value) })} className={inputCls} />
                </Field>
                <Field label="Число сеток">
                  <input type="number" min={2} max={200} value={spec.grids} onChange={(e) => setSpec({ ...spec, grids: Math.max(2, Number(e.target.value) || 2) })} className={inputCls} />
                </Field>
                <Field label="Шаг">
                  <select value={spec.spacing} onChange={(e) => setSpec({ ...spec, spacing: e.target.value })} className={inputCls}>
                    <option value="geometric">Геометрический</option>
                    <option value="arithmetic">Арифметический</option>
                  </select>
                </Field>
                <Field label="Стоп снизу">
                  <input type="number" value={round(spec.stop_lower)} onChange={(e) => setSpec({ ...spec, stop_lower: Number(e.target.value) || null })} className={inputCls} />
                </Field>
                <Field label="Стоп сверху">
                  <input type="number" value={round(spec.stop_upper)} onChange={(e) => setSpec({ ...spec, stop_upper: Number(e.target.value) || null })} className={inputCls} />
                </Field>
              </div>
              <div className="mt-3 flex flex-wrap gap-2 text-xs text-emerald-100/70">
                <Chip>цена {fmt(price)}</Chip>
                <Chip>шаг ≈ {fmt(stepPct(spec), 3)}%</Chip>
                <Chip>доход круга ≈ {fmt(stepPct(spec) - 0.04, 3)}% (после maker-комиссий)</Chip>
                <Chip>номинал {fmt(spec.investment * spec.leverage, 0)} USDT</Chip>
              </div>
              <button onClick={create} disabled={busy} className="mt-4 flex items-center gap-2 rounded-xl bg-emerald-500 px-5 py-2 text-sm font-bold text-slate-950 hover:bg-emerald-400 disabled:opacity-40">
                <Play size={16} /> Запустить (бумага)
              </button>
            </div>
            <Ladder spec={spec} price={price} />
          </div>
        )}

        {sizing && <SizingPanel sizing={sizing} />}

        {bt && <BacktestPanel bt={bt} />}
      </section>

      {/* Работающие сетки */}
      <section className="space-y-4">
        <h2 className="text-xl font-semibold text-emerald-200">Работающие сетки</h2>
        {bots.length === 0 && (
          <div className="rounded-2xl border border-emerald-950 bg-black/20 p-6 text-center text-emerald-100/50">
            Сеток нет. {state?.auto ? "Авто-режим откроет их на следующем тике." : "Запустите вручную или включите авто-режим."}
          </div>
        )}
        <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
          {bots.map((b) => (
            <BotCard key={b.id} bot={b} onStop={() => stopBot(b.id, b.symbol)} busy={busy} />
          ))}
        </div>
      </section>

      {/* История */}
      <section className="rounded-2xl border border-emerald-900 bg-black/30 p-5">
        <h2 className="mb-3 text-sm font-semibold uppercase tracking-wide text-emerald-100/50">Закрытые сетки</h2>
        {history.length === 0 ? (
          <div className="text-sm text-emerald-100/40">Пока пусто.</div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead className="text-xs uppercase text-emerald-100/40">
                <tr>
                  <th className="py-2 pr-4">Символ</th>
                  <th className="pr-4">Режим</th>
                  <th className="pr-4">Диапазон</th>
                  <th className="pr-4">Кругов</th>
                  <th className="pr-4">Доход сетки</th>
                  <th className="pr-4">Итог</th>
                  <th className="pr-4">Закрыта</th>
                  <th>Причина</th>
                </tr>
              </thead>
              <tbody>
                {history.map((h) => (
                  <tr key={h.id} className="border-t border-emerald-950/70">
                    <td className="py-2 pr-4 font-semibold text-emerald-200">{h.symbol}{h.auto ? " · авто" : ""}</td>
                    <td className="pr-4">{MODE_LABEL[h.spec?.mode] || h.spec?.mode} {h.spec?.leverage}×</td>
                    <td className="pr-4 text-emerald-100/70">{fmt(h.spec?.lower)}–{fmt(h.spec?.upper)}</td>
                    <td className="pr-4">{h.summary?.round_trips}</td>
                    <td className="pr-4">{fmt(h.summary?.grid_profit)}</td>
                    <td className={"pr-4 font-semibold " + toneCls(h.summary?.return_pct)}>{fmt(h.summary?.return_pct)}%</td>
                    <td className="pr-4 text-emerald-100/60">{h.stopped_at ? new Date(h.stopped_at).toLocaleString("ru-RU") : "—"}</td>
                    <td className="text-emerald-100/60">{STOP_LABEL[h.summary?.stopped] || h.summary?.stopped || "—"}</td>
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

// ── части ────────────────────────────────────────────────────────────────────

const BLOCK_LABEL: Record<string, string> = {
  envelope_empty: "конверт сетки пуст",
  below_venue_lot: "ячейка меньше минимального лота биржи",
  below_venue_min_cost: "ячейка дешевле минимального ордера биржи",
  below_venue_min_amount: "ячейка меньше минимального объёма биржи",
  below_min_level_usdt: "лимиты биржи недоступны, ячейка ниже пола",
  step_below_fees: "после округления шаг не окупает две комиссии",
  tick_collapses_levels: "шаг цены биржи схлопывает уровни",
};

function blockText(reason: string): string {
  const key = Object.keys(BLOCK_LABEL).find((k) => reason.startsWith(k));
  return key ? `${BLOCK_LABEL[key]} (${reason})` : reason;
}

function SizingPanel({ sizing }: { sizing: any }) {
  const b = sizing.budget || {};
  return (
    <div className={"mt-4 rounded-xl border p-4 text-sm " + (sizing.blocked ? "border-red-900 bg-red-950/30 text-red-100" : "border-emerald-950 bg-black/30 text-emerald-100/80")}>
      {sizing.blocked ? (
        <div className="font-semibold">Сетку не открыть: {blockText(String(sizing.blocked))}</div>
      ) : (
        <div className="font-semibold text-emerald-200">
          Размер под конверт и биржу: {sizing.grids} сеток{sizing.grids !== sizing.grids_requested ? ` (из ${sizing.grids_requested} — меньше нельзя по минимуму)` : ""}
        </div>
      )}
      <div className="mt-2 flex flex-wrap gap-2 text-xs">
        <Chip>бюджет {fmt(sizing.budget_usdt, 2)} USDT</Chip>
        <Chip>конверт {fmt(b.envelope_usdt, 2)} USDT, занято {fmt(b.used_usdt, 2)}</Chip>
        {sizing.cell_qty != null && <Chip>ячейка {fmt(sizing.cell_qty, 6)} · от {fmt(sizing.smallest_cell_usdt, 2)} USDT</Chip>}
        <Chip>
          минимум биржи{" "}
          {sizing.limits_available ? `${sizing.min_cost != null ? fmt(sizing.min_cost, 2) + " USDT" : "—"} / ${sizing.min_amount != null ? fmt(sizing.min_amount, 6) : "—"}` : "неизвестен"}
        </Chip>
        {sizing.min_step_pct != null && <Chip>мин. шаг {fmt(sizing.min_step_pct, 3)}%</Chip>}
      </div>
    </div>
  );
}

function BotCard({ bot, onStop, busy }: { bot: any; onStop: () => void; busy: boolean }) {
  const s = bot.summary || {};
  const sp: Spec = bot.spec;
  return (
    <div className="rounded-2xl border border-emerald-900 bg-black/30 p-5">
      <div className="flex items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2 text-lg font-bold text-emerald-200">
            {bot.symbol}
            <span className="rounded-full bg-slate-700 px-2 py-0.5 text-xs font-semibold text-white">{MODE_LABEL[sp.mode] || sp.mode}</span>
            <span className="rounded-full border border-emerald-800 px-2 py-0.5 text-xs text-emerald-100/70">{sp.leverage}×</span>
            {bot.auto && <span className="rounded-full border border-cyan-800 px-2 py-0.5 text-xs text-cyan-200">авто</span>}
          </div>
          <div className="mt-1 text-xs text-emerald-100/50">
            {fmt(sp.lower)}–{fmt(sp.upper)} · {sp.grids} сеток · шаг {fmt(sp.step_pct, 3)}% · стопы {fmt(sp.stop_lower)} / {fmt(sp.stop_upper)}
          </div>
          <div className="mt-0.5 text-xs text-emerald-100/40">с {new Date(bot.created_at).toLocaleString("ru-RU")}</div>
        </div>
        <button onClick={onStop} disabled={busy} className="flex items-center gap-1 rounded-lg bg-red-900/70 px-3 py-1.5 text-xs font-semibold text-red-100 hover:bg-red-800 disabled:opacity-40">
          <Square size={12} /> Стоп
        </button>
      </div>
      <div className="mt-4 grid gap-4 md:grid-cols-[1fr_180px]">
        <div className="text-sm">
          <Metric k="Итог" v={`${fmt(s.equity - sp.investment)} USDT (${fmt(s.return_pct)}%)`} tone={s.return_pct >= 0 ? "good" : "bad"} />
          <Metric k="Доход сетки" v={`${fmt(s.grid_profit)} USDT`} tone="good" />
          <Metric k="Нереализовано" v={`${fmt(s.unrealized)} USDT`} tone={s.unrealized >= 0 ? "good" : "bad"} />
          <Metric k="Комиссии" v={`${fmt(s.fees)} USDT`} />
          <Metric k="Фондирование" v={`${fmt(-(s.funding || 0))} USDT`} tone={(s.funding || 0) <= 0 ? "good" : "bad"} />
          <Metric k="Кругов / исполнений" v={`${s.round_trips} / ${s.fills}`} />
          <Metric k="Позиция" v={`${fmt(s.position_qty, 6)} · занято ячеек ${bot.cells_holding}/${bot.cells_total}`} />
          <Metric k="Макс. просадка" v={`${fmt(s.max_drawdown_pct)}%`} />
          <Metric k="Цена" v={fmt(s.last_price)} />
        </div>
        <Ladder spec={sp} price={s.last_price} levels={bot.levels} compact />
      </div>
    </div>
  );
}

function Ladder({ spec, price, levels, compact }: { spec: Spec; price: number | null; levels?: number[]; compact?: boolean }) {
  const lv = levels && levels.length ? levels : makeLevels(spec);
  const lo = spec.stop_lower ?? spec.lower;
  const hi = spec.stop_upper ?? spec.upper;
  const span = hi - lo || 1;
  const y = (p: number) => 100 - ((p - lo) / span) * 100;
  const h = compact ? 200 : 260;
  return (
    <div className="relative rounded-xl border border-emerald-950 bg-black/40" style={{ height: h }}>
      <div className="absolute inset-x-0 border-t border-dashed border-red-500/60" style={{ top: `${y(lo)}%` }} />
      <div className="absolute inset-x-0 border-t border-dashed border-red-500/60" style={{ top: `${y(hi)}%` }} />
      {lv.map((p, i) => (
        <div key={i} className="absolute inset-x-3 border-t border-emerald-700/40" style={{ top: `${y(p)}%` }} />
      ))}
      {price != null && price >= lo && price <= hi && (
        <div className="absolute inset-x-0 flex items-center" style={{ top: `${y(price)}%` }}>
          <div className="h-0.5 w-full bg-amber-400" />
          <span className="absolute right-1 -translate-y-1/2 rounded bg-amber-400 px-1 text-[10px] font-bold text-slate-950">{fmt(price)}</span>
        </div>
      )}
      <span className="absolute left-1 top-1 text-[10px] text-red-300/80">стоп {fmt(hi)}</span>
      <span className="absolute bottom-1 left-1 text-[10px] text-red-300/80">стоп {fmt(lo)}</span>
    </div>
  );
}

function BacktestPanel({ bt }: { bt: any }) {
  const ab = bt.alpha_beta || {};
  const halves = bt.alpha_beta_halves || [];
  return (
    <div className="mt-5 rounded-xl border border-slate-800 bg-slate-950/40 p-4 text-sm">
      <div className="mb-2 font-semibold text-emerald-200">Бэктест: {bt._key} · {bt.grids_run} сеток по 48 ч</div>
      <div className="grid grid-cols-2 gap-x-6 md:grid-cols-3">
        <Metric k="Средняя сетка" v={`${fmt(bt.mean_return_pct)}%`} tone={bt.mean_return_pct >= 0 ? "good" : "bad"} />
        <Metric k="По половинам" v={(bt.mean_return_pct_halves || []).map((x: number) => `${fmt(x)}%`).join(" / ")} />
        <Metric k="Сложный итог" v={`${fmt(bt.compounded_return_pct)}%`} tone={bt.compounded_return_pct >= 0 ? "good" : "bad"} />
        <Metric k="Альфа сетки" v={`${fmt(ab.alpha_pct, 3)}% ± ${fmt(ab.alpha_se, 3)}`} tone={ab.alpha_pct > 2 * ab.alpha_se ? "good" : "default"} />
        <Metric k="Альфа по половинам" v={halves.map((h: any) => (h ? `${fmt(h.alpha_pct, 3)}%` : "—")).join(" / ")} />
        <Metric k="Бета (ставка на ход)" v={fmt(ab.beta, 3)} />
        <Metric k="Худшая / лучшая" v={`${fmt(bt.worst_grid_pct)}% / ${fmt(bt.best_grid_pct)}%`} />
        <Metric k="Кругов" v={bt.round_trips} />
        <Metric k="Окончания" v={Object.entries(bt.ended_by || {}).map(([k, v]) => `${STOP_LABEL[k] || k} ${v}`).join(", ")} />
      </div>
      <p className="mt-3 text-xs text-emerald-100/50">
        Альфа — доход сетки при нулевом ходе цены за её жизнь. Перевес у сетки есть, только если альфа больше двух своих
        ошибок и положительна в обеих половинах. Бета — часть результата, которую дала ставка на направление.
      </p>
    </div>
  );
}

const inputCls = "w-full rounded-lg border border-emerald-900 bg-black/40 px-3 py-2 text-sm text-emerald-100 focus:border-emerald-600 focus:outline-none";

function Field({ label, children }: { label: string; children: any }) {
  return (
    <label className="block text-xs text-emerald-100/60">
      <span className="mb-1 block">{label}</span>
      {children}
    </label>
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

function Metric({ k, v, tone = "default" }: { k: string; v: any; tone?: "default" | "good" | "bad" }) {
  const cls = tone === "bad" ? "text-red-300" : tone === "good" ? "text-emerald-300" : "text-emerald-100";
  return (
    <div className="flex items-center justify-between gap-2 border-b border-emerald-950/60 py-1">
      <span className="text-emerald-100/50">{k}</span>
      <span className={"font-semibold " + cls}>{v}</span>
    </div>
  );
}

function Chip({ children }: { children: any }) {
  return <span className="rounded-full border border-emerald-800 bg-black/20 px-3 py-1">{children}</span>;
}

function makeLevels(spec: Spec): number[] {
  const n = Math.max(2, Math.floor(spec.grids));
  if (!(spec.lower > 0 && spec.upper > spec.lower)) return [];
  if (spec.spacing === "arithmetic") return Array.from({ length: n + 1 }, (_, i) => spec.lower + ((spec.upper - spec.lower) * i) / n);
  const r = Math.pow(spec.upper / spec.lower, 1 / n);
  return Array.from({ length: n + 1 }, (_, i) => spec.lower * Math.pow(r, i));
}

function stepPct(spec: Spec): number {
  const lv = makeLevels(spec);
  return lv.length > 1 ? (lv[1] / lv[0] - 1) * 100 : NaN;
}

function round(v: number | null | undefined): number | string {
  if (v == null || !Number.isFinite(v)) return "";
  const d = v >= 1000 ? 1 : v >= 10 ? 3 : 6;
  return Number(v.toFixed(d));
}

function fmt(v: any, d = 2) {
  const n = Number(v);
  if (!Number.isFinite(n)) return "—";
  if (Math.abs(n) >= 1000 && d === 2) return n.toFixed(1);
  return n.toFixed(d);
}

function tone(v: any): "good" | "bad" | "default" {
  const n = Number(v);
  return !Number.isFinite(n) || n === 0 ? "default" : n > 0 ? "good" : "bad";
}

function toneCls(v: any) {
  const n = Number(v);
  return !Number.isFinite(n) ? "" : n >= 0 ? "text-emerald-300" : "text-red-300";
}
