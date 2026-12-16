"use client";

// (#donchian-engine-2026-12-07) Дончиан 20/10 — пробой 20-барного канала →
// вход по открытию следующего бара, стоп 2 ATR, выход — закрытие за 10-барным
// каналом против позиции.
// (#donchian-universal-2026-12-10) Книга на каждый таймфрейм (1w…5m) —
// переключатель сверху; одно правило в барах своего таймфрейма.
// (#donchian-live-2026-12-10) Исполнение — свойство позиции: бумага, dry_run
// (путь реального ордера без отправки), live. Правило перехода — блок «Live».
// (#donchian-exits-2026-12-11) Выход книги — фиксация прибыли (цель +2R,
// половина на +1R и безубыток, трейлинг 3 ATR) или канал; задаётся
// DONCHIAN_EXITS, позиция живёт с тем выходом, с каким открыта.
// (#donchian-wfo-2026-12-16) Подбор настроек под таймфрейм (walk-forward):
// блок «Подбор настроек» — что выбрано, вердикт вне выборки, опорные правила.
// Книга торгует выбором, если ТФ в DONCHIAN_WFO_APPLY (выше бумаги — при accept).
// (#donchian-atrail-2026-12-16) Лонг и шорт подбираются раздельно; выход —
// канал или ступенчатый трейлинг (безубыток, трейлинг с порога, сужение с +3R).

import { useEffect, useRef, useState } from "react";
import AppShell from "../../components/AppShell";
import { apiGet, apiPost } from "../../lib/api";
import { useVisiblePolling } from "../../lib/useVisiblePolling";
import { Power, RefreshCw, TrendingUp, X } from "lucide-react";

const REASON: Record<string, string> = {
  stop: "стоп",
  channel_exit: "выход по каналу",
  manual: "вручную",
  stop_order_failed: "стоп на бирже не встал",
  exit_retry: "повтор выхода",
  take_profit: "цель +2R",
  stop_be: "безубыток",
  trail_stop: "трейлинг-стоп",
  reverse: "разворот",
};
const VARIANT_LABEL: Record<string, string> = {
  ema200: "EMA200",
  adx20: "ADX ≥ 20",
  liquid_hours: "часы ликвидности",
  costcap: "издержки ≤ 0.2R",
};
const EXIT_RULE: Record<string, string> = {
  tp2r: "цель +2R целиком, иначе канал",
  half1r_be: "половина на +1R, остаток — безубыток и канал",
  chandelier3: "трейлинг 3 ATR от экстремума, обратный пробой — разворот",
};
const VERDICT: Record<string, string> = { accept: "accept — перевес вне выборки", reject: "reject — перевеса нет", insufficient: "мало данных" };
const GROUP_LABEL: Record<string, string> = { base: "исходные монеты", ext: "расширение" };
const SIDE: Record<string, string> = { long: "Лонг", short: "Шорт" };

// Ступенчатый трейлинг "at10_20_20_10" (числа ×10) → «безубыток с +1R, трейлинг 2 ATR с +2R, 1 ATR с +3R»
function atrailLabel(kind: any): string | null {
  const m = /^at(\d+)_(\d+)_(\d+)_(\d+)$/.exec(String(kind || ""));
  if (!m) return null;
  const [be, act, k, tight] = m.slice(1).map((x) => Number(x) / 10);
  return `стоп 2 ATR${be > 0 ? `, безубыток с +${be}R` : ""}, трейлинг ${k} ATR с +${act}R, ${tight} ATR с +3R`;
}
// Клетка подбора "n20.at10_20_20_10.ema50.adx20.chop40" → «канал 20 · … · EMA50 · ADX ≥ 20 · CHOP < 40»
function paramsLabel(key: any): string {
  const m = /^n(\d+)\.(channel|trail\d+|at\d+_\d+_\d+_\d+)\.ema(\d+)\.adx(\d+)\.chop(\d+)$/.exec(String(key || ""));
  if (!m) return String(key || "—");
  const n = Number(m[1]);
  const exitN: Record<number, number> = { 10: 5, 20: 10, 30: 15, 55: 20 };
  const parts = [`канал ${n}`];
  if (m[2] === "channel") parts.push(`выход по каналу ${exitN[n] ?? Math.floor(n / 2)}, стоп 2 ATR`);
  else parts.push(atrailLabel(m[2]) || `стоп и трейлинг ${m[2].slice(5)} ATR`);
  if (m[3] !== "0") parts.push(`EMA${m[3]}`);
  if (m[4] !== "0") parts.push(`ADX ≥ ${m[4]}`);
  if (m[5] !== "0") parts.push(`CHOP < ${m[5]}`);
  return parts.join(" · ");
}
function isTrail(kind: any): boolean {
  return kind === "chandelier3" || /^trail\d+$/.test(String(kind || "")) || atrailLabel(kind) !== null;
}
// настройки подбора группы по сторонам: { long: key|null, short: key|null }
function sidesWithParams(byGroup: any): string[] {
  return ["long", "short"].filter((sd) => byGroup && byGroup[sd]);
}
const MODE: Record<string, string> = { paper: "бумага", dry_run: "dry run", live: "LIVE" };
const TF_LABEL: Record<string, string> = { "1w": "W1", "1d": "D1", "4h": "H4", "1h": "H1", "15m": "M15", "5m": "M5" };
const TF_MS: Record<string, number> = { "1w": 604_800_000, "1d": 86_400_000, "4h": 14_400_000, "1h": 3_600_000, "15m": 900_000, "5m": 300_000 };
const BAR_WORD: Record<string, string> = { "1w": "недель", "1d": "дней", "4h": "баров 4h", "1h": "баров 1h", "15m": "баров 15m", "5m": "баров 5m" };

export default function DonchianPage() {
  const [tf, setTf] = useState("1d");
  const [state, setState] = useState<any>(null);
  const [books, setBooks] = useState<any[]>([]);
  const [live, setLive] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const loadingRef = useRef(false);
  const tfRef = useRef("1d");

  async function load() {
    if (loadingRef.current) return;
    loadingRef.current = true;
    const cur = tfRef.current;
    try {
      const [st, bk] = await Promise.all([apiGet(`/donchian/state?tf=${cur}`), apiGet("/donchian/books")]);
      if (cur !== tfRef.current) return;
      setState(st);
      setBooks(bk?.books || []);
      setErr(null);
      // Капитал и конверт читаются с биржи — только когда книга выше бумаги.
      if (st?.live?.configured_mode && st.live.configured_mode !== "paper") {
        setLive(await apiGet(`/donchian/live?tf=${cur}`));
      } else {
        setLive(null);
      }
    } catch (e: any) {
      setErr(e?.message || String(e));
    } finally {
      loadingRef.current = false;
    }
  }

  useEffect(() => {
    tfRef.current = tf;
    setState(null);
    setLive(null);
    loadingRef.current = false;
    load();
  }, [tf]);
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
      await apiPost(`/donchian/auto?tf=${tf}`, { enabled: next });
    });

  const closePos = (sym: string, mode: string) =>
    run(async () => {
      const where = mode === "live" ? "РЕАЛЬНЫМ рыночным ордером на бирже" : `по рынку (${MODE[mode] || mode})`;
      if (!window.confirm(`Закрыть позицию ${sym} книги ${TF_LABEL[tf] || tf} ${where}?`)) return;
      await apiPost(`/donchian/positions/${encodeURIComponent(sym)}/close?tf=${tf}`);
    });

  const clearHalt = () =>
    run(async () => {
      const h = state?.live?.halt;
      if (!window.confirm(`Снять остановку live книги ${TF_LABEL[tf] || tf}? Причина: ${h?.reason || "—"} — ${h?.detail || ""}`)) return;
      await apiPost(`/donchian/live/clear-halt?tf=${tf}`);
    });

  const eq = state?.equity || {};
  const rule = state?.rule || {};
  const positions: any[] = state?.positions || [];
  const history: any[] = state?.history || [];
  const totals = state?.totals || {};
  const watch: Record<string, any> = state?.watch || {};
  const watchRows = Object.entries(watch).sort((a, b) => a[0].localeCompare(b[0]));
  // закрытие последнего проверенного бара: сигнал в таблице уровней — про него
  const lastBarTs = watchRows.reduce((m, [, w]: [string, any]) => Math.max(m, Number(w?.bar_ts) || 0), 0);
  const lastBarClose = lastBarTs ? lastBarTs + (TF_MS[tf] || 0) : null;
  const breakouts = watchRows.filter(([, w]: [string, any]) => w?.breakout).length;
  const lv = state?.live || {};
  const bars = BAR_WORD[tf] || "баров";

  return (
    <AppShell>
      <header className="flex flex-col gap-4 md:flex-row md:items-center md:justify-between">
        <div>
          <h1 className="flex items-center gap-3 text-3xl font-bold text-emerald-300">
            <TrendingUp /> Дончиан
          </h1>
          <p className="mt-1 max-w-3xl text-sm text-emerald-100/60">
            {TF_LABEL[tf] || tf}: пробой канала {rule.entry_n ?? 20} {bars} — вход по открытию следующего бара, стоп {rule.stop_atr ?? 2} ATR,
            выход — закрытие за каналом {rule.exit_n ?? 10} {bars} против позиции
            {state?.exit_kind && state.exit_kind !== "channel" ? ` (новые позиции: ${EXIT_RULE[state.exit_kind] || state.exit_kind})` : ""}. Риск{" "}
            {rule.risk_pct ?? "—"}% на сделку, стороны:{" "}
            {(rule.sides || []).map((s: string) => SIDE[s] || s).join(" и ") || "—"}
            {state?.variant && state.variant !== "none" ? `, фильтр ${VARIANT_LABEL[state.variant] || state.variant}` : ""}. Исполнение:{" "}
            {MODE[lv.effective_mode] || lv.effective_mode || "бумага"}.
            {["base", "ext"].some((g) => sidesWithParams(state?.params?.[g]).length)
              ? ` Настройки подбора: ${["base", "ext"]
                  .flatMap((g) =>
                    sidesWithParams(state.params[g]).map((sd) => `${GROUP_LABEL[g]}, ${SIDE[sd].toLowerCase()} — ${paramsLabel(state.params[g][sd])}`),
                  )
                  .join("; ")}.`
              : ""}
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

      <nav className="flex flex-wrap gap-2">
        {(books.length ? books : [{ tf: "1d" }]).map((b: any) => (
          <button
            key={b.tf}
            onClick={() => setTf(b.tf)}
            className={
              "rounded-xl border px-3 py-2 text-sm font-semibold " +
              (b.tf === tf ? "border-emerald-400 bg-emerald-900 text-emerald-100" : "border-emerald-900 bg-black/30 text-emerald-100/70 hover:bg-emerald-950")
            }
            title={b.validated_groups?.length ? `перевес подтверждён: ${b.validated_groups.join(", ")}` : "перевес не подтверждён — только бумага"}
          >
            {TF_LABEL[b.tf] || b.tf}
            <span className="ml-2 text-xs font-normal text-emerald-100/50">
              {b.active === false ? "выкл" : MODE[b.effective_mode] || "бумага"}
              {b.validated_groups?.length ? " ✓" : ""}
              {["base", "ext"].some((g) => sidesWithParams(b.params?.[g]).length) ? " · подбор" : ""}
              {b.positions ? ` · ${b.positions} поз.` : ""}
            </span>
          </button>
        ))}
      </nav>

      {err && <div className="rounded-xl border border-red-900 bg-red-950/30 px-4 py-2 text-sm text-red-200">{err}</div>}

      <div className="rounded-2xl border border-amber-900/60 bg-amber-950/20 p-4 text-sm text-amber-100/90">
        D1 проверен 07.12 на 6.5 годах (2020–2026, 15 исходных монет): правило лучше случайного входа на +0.52R / +0.45R за сделку в
        обеих половинах истории. Бэктест портфеля: риск 1% — около 58% в год при просадке до −53%; 2% — около 90% при −77%.
        Прибыльна примерно треть сделок; весь итог дают редкие длинные тренды. 20 дополнительных монет 09.12 проверку не прошли —
        только бумага. Остальные таймфреймы — то же правило в своих барах: в деньги идут, только если пройдут ту же проверку
        (/analytics/donchian-tf-test?tf=…).
      </div>

      <LiveBlock lv={lv} live={live} busy={busy} onClearHalt={clearHalt} />

      <WfoBlock state={state} tf={tf} />

      <section className="grid grid-cols-2 gap-4 md:grid-cols-3 xl:grid-cols-6">
        <Card title="Новые входы" value={state?.auto ? "ВКЛ" : "ВЫКЛ"} tone={state?.auto ? "good" : "warn"} sub={state?.enabled === false ? "движок выключен в конфиге" : ""} />
        <Card title="Капитал книги" value={`${fmt(eq.current)} USDT`} sub={`старт ${fmt(eq.start)} · ${fmtPct(eq.return_pct)}`} tone={tone(eq.return_pct)} />
        <Card title="Реализовано" value={`${fmt(eq.realized)} USDT`} tone={tone(eq.realized)} sub={`funding ${fmt(eq.funding_paid)}`} />
        <Card title="Нереализовано" value={`${fmt(eq.unrealized)} USDT`} tone={tone(eq.unrealized)} />
        <Card title="Открыто позиций" value={positions.length} sub={`номинал/капитал ${fmt(eq.notional_to_equity)}×`} />
        <Card title="Закрыто сделок" value={totals.closed ?? 0} sub={`в плюсе ${totals.wins ?? 0} · ср. ${fmt(totals.avg_r)}R · Σ ${fmt(totals.sum_r)}R`} tone={tone(totals.sum_r)} />
        {/* (#donchian-exits-2026-12-11) Сколько R съедают издержки: плюс до издержек и минус после — дело не в направлении */}
        {state?.costs ? (
          <Card
            title="Издержки в R на сделку"
            value={`${fmt(state.costs.closed ? state.costs.avg_cost_r : state.costs.open_median_cost_r)}R`}
            sub={
              state.costs.closed
                ? `до издержек ср. ${fmt(state.costs.avg_gross_r)}R · после ${fmt(state.costs.avg_r)}R` +
                  (state.costs.open_median_cost_r != null ? ` · у открытых ≈${fmt(state.costs.open_median_cost_r)}R` : "")
                : "медиана у открытых позиций"
            }
            // красная — когда издержки сами по себе ≥ 0.2R (порог costcap), а не по знаку итога
            tone={(state.costs.closed ? state.costs.avg_cost_r : state.costs.open_median_cost_r) >= 0.2 ? "bad" : "default"}
          />
        ) : null}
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
                  <th className="pr-3">Режим</th>
                  <th className="pr-3">Сторона</th>
                  <th className="pr-3">Вход</th>
                  <th className="pr-3">Цена</th>
                  <th className="pr-3">Стоп</th>
                  <th className="pr-3">Выход</th>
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
                    <td className="py-2 pr-3 font-semibold text-emerald-200">
                      {p.symbol}
                      {p.params ? (
                        <span className="ml-1 text-xs font-normal text-sky-300/80" title={paramsLabel(p.params)}>
                          подбор
                        </span>
                      ) : null}
                    </td>
                    <td className={"pr-3 " + (p.mode === "live" ? "font-bold text-amber-300" : "text-emerald-100/60")}>
                      {MODE[p.mode] || p.mode}
                      {p.pending_exit ? <span className="ml-1 text-red-300" title={p.pending_exit.error}>выход повторяется</span> : null}
                    </td>
                    <td className={"pr-3 " + (p.side === "long" ? "text-emerald-300" : "text-red-300")}>{SIDE[p.side] || p.side}</td>
                    <td className="pr-3">{fmtPx(p.entry)}</td>
                    <td className="pr-3">{fmtPx(p.mark)}</td>
                    <td className="pr-3">
                      {fmtPx(p.stop)} <span className="text-emerald-100/40">({fmt(p.stop_pct)}%)</span>
                      {p.mode === "live" ? (
                        <span className={"ml-1 text-xs " + (p.stop_on_exchange ? "text-emerald-300" : "text-red-300")}>
                          {p.stop_on_exchange ? "на бирже" : "нет на бирже"}
                        </span>
                      ) : null}
                    </td>
                    <td className="pr-3">
                      {isTrail(p.exit_kind) ? (
                        p.atrail ? (
                          p.trail_active ? "трейлинг (стоп)" : p.be_done ? "безубыток (стоп)" : `стоп; безубыток с +${p.atrail.be_r}R`
                        ) : (
                          "трейлинг (стоп)"
                        )
                      ) : (
                        <>
                          {p.exit_kind === "tp2r" ? <span className="mr-1">цель {fmtPx(p.tp)} ·</span> : null}
                          {p.exit_kind === "half1r_be" ? (
                            <span className="mr-1">{p.partial ? `½ взята ${fmtPx(p.partial.px)} ·` : `½ на ${fmtPx(p.p1)} ·`}</span>
                          ) : null}
                          канал {fmtPx(p.channel_exit_level)}
                        </>
                      )}
                    </td>
                    <td className="pr-3">{fmt(p.notional)}</td>
                    <td className={"pr-3 " + toneCls(p.unrealized_usdt)}>{fmt(p.unrealized_usdt)}</td>
                    <td className={"pr-3 " + toneCls(p.r_open)}>{fmt(p.r_open)}</td>
                    <td className="pr-3 text-emerald-100/60">{fmtDate(p.opened_at)}</td>
                    <td>
                      <button onClick={() => closePos(p.symbol, p.mode)} disabled={busy} className="rounded-lg p-1 text-red-300 hover:bg-red-950/50 disabled:opacity-50" title="Закрыть вручную">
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
        <h2 className="mb-1 text-sm font-semibold uppercase tracking-wide text-emerald-100/50">Уровни на следующий бар</h2>
        <p className="mb-3 text-xs text-emerald-100/40">
          Закрытие бара выше «пробоя вверх» — лонг, ниже «пробоя вниз» — шорт. Каналы пересчитываются после закрытия каждого бара.
          {" "}«Сигнал» — пробой на последнем закрытом баре{lastBarClose ? ` (закрылся ${fmtDate(lastBarClose)})` : ""}:{" "}
          {breakouts ? `пробой у ${breakouts} из ${watchRows.length}` : "пробоя нет ни у одной монеты"}
          {tf === "1d" || tf === "1w" ? " — на старших ТФ пробой бывает в отдельные дни, чаще у всех «нет»." : "."}
        </p>
        {watchRows.length === 0 ? (
          <div className="text-sm text-emerald-100/50">Уровни появятся после первого закрытого бара.</div>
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
                  <th className="pr-3">Сигнал</th>
                </tr>
              </thead>
              <tbody>
                {watchRows.map(([sym, w]) => (
                  <tr key={sym} className="border-t border-emerald-950/60">
                    <td className="py-2 pr-3 font-semibold text-emerald-200">
                      {sym}
                      {w.params ? (
                        <span
                          className="ml-1 text-xs font-normal text-sky-300/80"
                          title={Object.entries(w.params)
                            .map(([sd, k]: [string, any]) => `${SIDE[sd] || sd}: ${paramsLabel(k)}`)
                            .join("\n")}
                        >
                          подбор
                        </span>
                      ) : null}
                    </td>
                    <td className="pr-3">{fmtPx(w.close)}</td>
                    <td className="pr-3">{fmtPx(w.next_entry_high)}</td>
                    <td className="pr-3 text-emerald-100/60">{fmtPct(dist(w.close, w.next_entry_high))}</td>
                    <td className="pr-3">{fmtPx(w.next_entry_low)}</td>
                    <td className="pr-3 text-emerald-100/60">{fmtPct(dist(w.close, w.next_entry_low))}</td>
                    <td className="pr-3">{fmtPx(w.atr)}</td>
                    <td className={"pr-3 " + (w.breakout === "long" ? "text-emerald-300" : w.breakout === "short" ? "text-red-300" : "text-emerald-100/40")}>
                      {w.breakout ? SIDE[w.breakout] : "нет"}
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
                  <th className="pr-3">Режим</th>
                  <th className="pr-3">Сторона</th>
                  <th className="pr-3">Вход</th>
                  <th className="pr-3">Выход</th>
                  <th className="pr-3">Причина</th>
                  <th className="pr-3">Итог</th>
                  <th className="pr-3">R</th>
                  <th className="pr-3" title="Live: R бумажного двойника — те же сигналы по ценам решения и модели издержек">R бумаги</th>
                  <th className="pr-3">Открыта</th>
                  <th className="pr-3">Закрыта</th>
                </tr>
              </thead>
              <tbody>
                {history.map((h, i) => (
                  <tr key={`${h.symbol}-${h.closed_at}-${i}`} className="border-t border-emerald-950/60">
                    <td className="py-2 pr-3 font-semibold text-emerald-200">{h.symbol}</td>
                    <td className={"pr-3 " + (h.mode === "live" ? "font-bold text-amber-300" : "text-emerald-100/60")}>{MODE[h.mode || "paper"] || h.mode}</td>
                    <td className={"pr-3 " + (h.side === "long" ? "text-emerald-300" : "text-red-300")}>{SIDE[h.side] || h.side}</td>
                    <td className="pr-3">{fmtPx(h.entry)}</td>
                    <td className="pr-3">{fmtPx(h.exit)}</td>
                    <td className="pr-3 text-emerald-100/70">
                      {REASON[h.reason] || h.reason}
                      {h.partial ? <span className="ml-1 text-emerald-100/40">(½ на {fmtPx(h.partial.px)})</span> : null}
                    </td>
                    <td className={"pr-3 " + toneCls(h.pnl_usdt)}>{fmt(h.pnl_usdt)}</td>
                    <td className={"pr-3 " + toneCls(h.r)}>{fmt(h.r)}</td>
                    <td className={"pr-3 " + toneCls(h.r_model)}>{h.mode === "live" ? fmt(h.r_model) : "—"}</td>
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

// (#donchian-live-2026-12-10) Правило перехода в live и состояние live-счёта.
function LiveBlock({ lv, live, busy, onClearHalt }: { lv: any; live: any; busy: boolean; onClearHalt: () => void }) {
  if (!lv || !lv.configured_mode) return null;
  const ev = lv.dry_run_evidence || {};
  const blockers: string[] = lv.go_live_blockers || [];
  const led = (lv.ledgers || {}).live || {};
  const cap = live?.capital || null;
  const modeCls = lv.effective_mode === "live" ? "text-amber-300" : lv.effective_mode === "dry_run" ? "text-sky-300" : "text-emerald-200";
  return (
    <section className="rounded-2xl border border-amber-900/60 bg-black/30 p-5">
      <h2 className="mb-3 text-sm font-semibold uppercase tracking-wide text-emerald-100/50">Live — правило перехода</h2>
      <div className="grid grid-cols-2 gap-4 md:grid-cols-4">
        <div>
          <div className="text-xs text-emerald-100/50">Режим (задан → действует)</div>
          <div className={`text-lg font-bold ${modeCls}`}>
            {MODE[lv.configured_mode] || lv.configured_mode} → {MODE[lv.effective_mode] || lv.effective_mode}
          </div>
        </div>
        <div>
          <div className="text-xs text-emerald-100/50">Перевес подтверждён</div>
          <div className="text-lg font-bold text-emerald-200">{(lv.validated_groups || []).join(", ") || "нет"}</div>
        </div>
        <div>
          <div className="text-xs text-emerald-100/50">Чистые входы dry run</div>
          <div className={"text-lg font-bold " + (ev.ok ? "text-emerald-300" : "text-yellow-300")}>
            {ev.clean ?? 0} / {ev.need ?? "—"}
          </div>
          {ev.last?.would_reject ? <div className="text-xs text-red-300">последний: {ev.last.would_reject}</div> : null}
        </div>
        <div>
          <div className="text-xs text-emerald-100/50" title="Сумма закрытых live-сделок Дончиана. Баланс счёта — строкой ниже («Капитал робота на бирже»).">
            Результат live-сделок
          </div>
          <div className={"text-lg font-bold " + toneCls(led.realized)}>{fmt(led.realized)} USDT</div>
          <div className="text-xs text-emerald-100/50">
            сделок {led.closed ?? 0} · просадка {fmt(lv.drawdown_pct)}% · разрыв к бумаге {fmt(lv.execution_gap?.mean_r, 3)}R
          </div>
        </div>
      </div>
      {cap ? (
        <div className="mt-3 text-xs text-emerald-100/60">
          Капитал робота на бирже {fmt(cap.robot_capital)} USDT (свободно {fmt(cap.free_usdt)}, маржа открытых live-позиций Дончиана {fmt(cap.donchian_margin)}) ·
          конверт {fmt(cap.envelope_pct, 0)}% = {fmt(cap.envelope_usdt)} USDT · на книгу {fmt(cap.book_capital)} USDT
          {cap.source === "exchange_unavailable" ? " · баланс биржи не прочитан" : ""}
        </div>
      ) : null}
      {lv.halt ? (
        <div className="mt-3 flex flex-wrap items-center gap-3 rounded-xl border border-red-900 bg-red-950/30 px-4 py-2 text-sm text-red-200">
          <span>
            Остановлено: {lv.halt.reason} — {lv.halt.detail} ({fmtDate(lv.halt.at)}). Новые входы идут в dry run, открытые позиции
            ведутся до выхода.
          </span>
          <button onClick={onClearHalt} disabled={busy} className="rounded-lg bg-red-500 px-3 py-1 font-bold text-slate-950 hover:bg-red-400 disabled:opacity-50">
            Снять остановку
          </button>
        </div>
      ) : null}
      {blockers.length ? (
        <ul className="mt-3 list-disc space-y-1 pl-5 text-sm text-yellow-200/90">
          {blockers.map((b) => (
            <li key={b}>{b}</li>
          ))}
        </ul>
      ) : lv.effective_mode === "live" ? (
        <div className="mt-3 text-sm text-amber-300">Все условия выполнены — новые входы по проверенным ячейкам идут реальными ордерами.</div>
      ) : null}
    </section>
  );
}

// (#donchian-wfo-2026-12-16) Подбор настроек: чем торгует книга, вердикт вне выборки, фолды, опорные правила — по сторонам
function WfoBlock({ state, tf }: { state: any; tf: string }) {
  const wfo: Record<string, any> = state?.wfo || {};
  const reasons: Record<string, any> = state?.params_reason || {};
  const run = `/analytics/donchian-wfo?tf=${tf}&refresh=true`;
  const verdictCls = (v: any) => (v === "accept" ? "text-emerald-300" : v === "reject" ? "text-red-300" : "text-amber-300");
  return (
    <section className="rounded-2xl border border-sky-900/60 bg-black/30 p-5">
      <h2 className="mb-1 text-sm font-semibold uppercase tracking-wide text-emerald-100/50">Подбор настроек (walk-forward)</h2>
      <p className="mb-3 text-xs text-emerald-100/40">
        Лонг и шорт подбираются раздельно. Сетка: канал 10/20/55; выход по каналу или ступенчатый трейлинг (стоп 2 ATR, безубыток с
        +1…1.5R, трейлинг с +1.5…2.5R, сужение с +3R); фильтры EMA50/200, ADX ≥ 20, Choppiness &lt; 40. История делится на 4 периода;
        настройки для следующего выбираются только по сделкам, закрытым раньше. Вердикт — по сделкам, которых подбор не видел, против
        случайного входа ({wfo.base?.controls_per_trade || wfo.ext?.controls_per_trade || "несколько"} случайных входов на сделку).
        Средний R выбора на всей истории — в выборке и перевесом не является.
        {state?.wfo_applied ? "" : " Подбор для этого ТФ не включён (DONCHIAN_WFO_APPLY) — книга торгует правилом 07.12."}
      </p>
      <div className="grid gap-4 md:grid-cols-2">
        {["base", "ext"].map((g) => {
          const w = wfo[g];
          return (
            <div key={g} className="rounded-xl border border-emerald-950 bg-black/20 p-3 text-sm">
              <div className="mb-1 font-semibold text-emerald-200">{GROUP_LABEL[g]}</div>
              {!w ? (
                <div className="text-xs text-emerald-100/50">Прогона ещё не было: {run}</div>
              ) : (
                <>
                  <div className="text-xs text-emerald-100/40">прогон {fmtDate(w.at)}</div>
                  {["long", "short"].map((sd) => {
                    const x = (w.sides || {})[sd];
                    const traded = state?.params?.[g]?.[sd];
                    return (
                      <div key={sd} className="mt-2 border-t border-emerald-950/60 pt-2">
                        <div className="flex flex-wrap items-baseline gap-2">
                          <span className="font-semibold text-emerald-100">{SIDE[sd]}</span>
                          <span className={"font-semibold " + verdictCls(x?.verdict)}>{VERDICT[x?.verdict] || x?.verdict || "—"}</span>
                        </div>
                        <div className="text-xs text-emerald-100/60">
                          {traded ? `Торгуется: ${paramsLabel(traded)}` : reasons?.[g]?.[sd] || "—"}
                        </div>
                        {x ? (
                          <>
                            <div className="text-xs text-emerald-100/60">
                              Вне выборки: {x.oos?.n ?? 0} сделок · ср. {fmt(x.oos?.rule_r)}R против случайного входа {fmt(x.oos?.control_r)}R
                              {x.checks?.rule_minus_control_halves
                                ? ` · перевес по половинам ${x.checks.rule_minus_control_halves.map((v: any) => fmt(v)).join(" / ")}R`
                                : ""}
                              {x.checks?.symbols_positive ? ` · монет в плюсе ${x.checks.symbols_positive}` : ""}
                              {x.checks?.thresholds ? ` · порог перевеса ${x.checks.thresholds.min_edge_r}R` : ""}
                            </div>
                            <div className="text-xs text-emerald-100/60">
                              Выбор сейчас: {x.selected ? paramsLabel(x.selected) : "нет клетки с достаточным числом сделок"}
                              {x.selected_in_sample?.n ? ` (в выборке ${x.selected_in_sample.n} сделок, ср. ${fmt(x.selected_in_sample.avg_r)}R)` : ""}
                            </div>
                            <table className="mt-1 w-full text-xs">
                              <tbody>
                                {(x.per_fold || []).map((f: any) => (
                                  <tr key={f.fold} className="border-t border-emerald-950/40">
                                    <td className="py-1 pr-2 text-emerald-100/50">
                                      {f.from} — {f.to}
                                    </td>
                                    <td className="pr-2" title={f.selected || ""}>
                                      {f.selected ? paramsLabel(f.selected) : "—"}
                                    </td>
                                    <td className={"pr-2 " + toneCls(f.oos?.avg_r)}>{f.oos?.n ? `${fmt(f.oos.avg_r)}R (${f.oos.n})` : "—"}</td>
                                    <td className="text-emerald-100/50">случ. {fmt(f.oos?.control_avg_r)}R</td>
                                  </tr>
                                ))}
                              </tbody>
                            </table>
                          </>
                        ) : null}
                      </div>
                    );
                  })}
                  <div className="mt-2 border-t border-emerald-950/60 pt-2 text-xs text-emerald-100/60">
                    {Object.entries(w.refs || {}).map(([name, r]: [string, any]) => (
                      <div key={name}>
                        {name === "video" ? "Правило из видео" : "Правило 07.12"} ({paramsLabel(r.cell)}), вся история:{" "}
                        {["both", "long", "short"]
                          .map((part) => {
                            const x = r[part] || {};
                            const label = part === "both" ? "обе стороны" : SIDE[part].toLowerCase();
                            return `${label} ${x.verdict?.verdict || "—"} (${fmt(x.rule_r)}R против ${fmt(x.control_r)}R, ${x.n ?? 0})`;
                          })
                          .join("; ")}
                      </div>
                    ))}
                  </div>
                </>
              )}
            </div>
          );
        })}
      </div>
    </section>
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
