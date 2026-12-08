"use client";

import { useMemo, useRef, useState } from "react";
import GradeBadge from "../../components/GradeBadge";
import AppShell from "../../components/AppShell";
import { apiGet } from "../../lib/api";
import { useVisiblePolling } from "../../lib/useVisiblePolling";
import ImpulseLatchLine from "../../components/ImpulseLatchLine";
import { CLOSE_REASON_LABELS } from "../../lib/closeReasons";
import { RefreshCw } from "lucide-react";

const IMPORTANT_DECISIONS = [
  "ready_to_publish",
  "published_signal_created",
  "signal_published",

  "active_signal_already_exists",

  "wait_better_entry_rr",
  "candidate_but_wait_confirmation",

  "net_rr_too_low",
  "required_margin_exceeds_balance",
  "required_margin_exceeds_free_margin",
  "max_active_signals_reached",
  "trade_plan_rejected",

  "quality_grade_too_low",
  "setup_quality_too_low",

  "watch_long",
  "watch_short",
  "watch_expired",
  "watch_cooldown",

  "short_candidate_but_shorts_disabled",
  "skip_no_trade_conditions",

  // lifecycle: открытия и выходы
  "position_opened",
  "scalp_flow_exit",
  "scalp_breakeven_lock",
  "failed_setup_exit",
  "protective_trailing_stop",
  "protective_breakeven_profit_guard",
  "adaptive_mfe_capture",
  "trend_ride_trailing_stop",
  "trend_capture_band",
  "stop_loss",
  "tp2_reached",

  // защита от чурна: перезаход по цене хуже собственного выхода
  "reentry_cooldown_active",
  "reentry_adverse_price",

  // depth + anti-drain (новые коды бэкенда)
  "blocked_depth_gate",
  "blocked_post_loss_cooldown",
  "blocked_active_signal_per_symbol",
  "blocked_bad_trade_economics",
  "blocked_position_margin_limit",
  "blocked_total_margin_limit",

  // production gate (RR/качество) — синхронизация с правками бэка
  "b_rr_tp1_too_low",
  "a_rr_tp1_too_low",
  "a_plus_rr_tp1_too_low",
  "b_rr_tp2_too_low",
  "a_rr_tp2_too_low",
  "a_plus_rr_tp2_too_low",
  "tp1_net_pnl_below_min_usdt",

  // lifecycle: новые выходы
  "breakeven_lock",
  "adaptive_post_tp1_stop",

  // (#audit-2026-08-27) Список не обновлялся под переписанный 24.08 гейт
  // достижимости TP2 и под extended_from_ema20 — эти коды реально доминируют
  // среди live-блокировок, но были невидимы на дашборде.
  "tp2_reached_too_rarely",
  // (#momentum-late-2026-09-12) Гейт импульса по тренду в enforce.
  "momentum_aligned_late_entry",
  "extended_from_ema20",
  "extended_from_ema20_shadow",
  // (#target-geometry-2026-12-04) первая цель ближе стопа — сделка не берётся
  "target_below_stop",
  "target_below_stop_shadow",
  // (#market-path-2026-12-04) план отрицателен на ходе цены после похожих входов
  "plan_negative_on_market_paths",
  "symbol_policy_confidence_too_low",
  "symbol_policy_rr_tp1_too_low",
  "symbol_policy_rr_tp2_too_low",
  "symbol_policy_publish_blocked",

  // (#decision-allowlist-2026-09-07) Список — белый, и это уже второй раз, когда
  // он отстаёт от бэкенда (см. пометку 27.08 выше). Отсутствующий код не
  // «показывается без ярлыка» — событие отфильтровывается ЦЕЛИКОМ, до всякой
  // отрисовки. Ярлыки для молчания при этом были написаны ещё 04–05.09: работа
  // сделана с обеих сторон, а список посередине её съедал.
  //
  // Обе оси молчания. Ради них лента и заводилась: 04.09 система молчала семь
  // часов, и с экрана это было неотличимо от остановки робота.
  "loop_skip_validation_gates",
  "loop_skip_exchange_switch",
  "loop_skip_live_safety",
  // (#no-paper-equity-in-live-2026-09-17) Баланс счёта в live не прочитан или пуст.
  "loop_skip_live_balance",
  "loop_resumed",
  "scan_no_candidate",
  "scan_candidates_resumed",

  // Доминирующая причина отказа на сегодня — и единственная, где видно защёлку
  // импульса и вооружённое семейство условий.
  "tz_entry_conditions",

  "blocked_by_ml",
  "entry_zone_support_too_far",

  // Остаток жизненного цикла: эти коды пишет тот же реестр, а в списке их не
  // было — то есть достижение TP1 и выход в безубыток лента не показывала.
  "tp1_reached",
  "breakeven_stop",
  "post_tp1_lock_stop",
  "signal_expired",
  "position_already_open",

  // (#decision-allowlist-close-reasons-2026-09-12) Все причины закрытия — из
  // общего модуля ярлыков. Третий раз список отставал от бэкенда: закрытия
  // этапа TP2 (tp2_trail_stop, tp2_trail_giveback), трейлы и выходы ТЗ лента
  // отбрасывала целиком. Причина, у которой есть ярлык, теперь проходит сама —
  // а ярлык обязателен по контрактному тесту.
  ...Object.keys(CLOSE_REASON_LABELS),
];

// (#blockers-by-status-2026-09-14) Любое событие со статусом blocked/rejected —
// важное само по себе: белый список выше отставал от бэкенда в четвёртый раз
// (14.09 лимит кластера давал половину ленты и не показывался вовсе). Список
// остаётся для решений с другими статусами — открытия, выходы, watch.
const BLOCKING_STATUSES = new Set(["blocked", "rejected"]);

// Псевдосимвол событий про весь цикл — services/loop_skip_reporter.py SYSTEM_SYMBOL.
const SYSTEM_SYMBOL = "SYSTEM";

// Первая часть кода отказа по символу (workers/robot_loop.py, _scan_skips):
// "no_analysis", "hold:<причина>", "<setup_decision>:<комментарий сетапа>".
const SCAN_STAGE_LABELS: Record<string, string> = {
  no_analysis: "нет анализа",
  hold: "нет сетапа",
  wait: "сетап ждёт",
  reject: "сетап отклонён",
  trend_blocked_by_entry_gate: "тренд закрыт гейтом входа",
};

export default function IntelligencePage() {
  const [scanData, setScanData] = useState<any>(null);
  const [events, setEvents] = useState<any[]>([]);
  const [loading, setLoading] = useState(false);
  const [scanStatusFilter, setScanStatusFilter] = useState("actionable");
  const [openSym, setOpenSym] = useState<string | null>(null);

  const [analytics, setAnalytics] = useState<any>(null);
  const [funnel, setFunnel] = useState<any>(null);

  const loadingRef = useRef(false);

  async function loadScan() {
    if (loadingRef.current) return;

    loadingRef.current = true;
    setLoading(true);

    try {
      const [scanResponse, eventsResponse, analyticsResponse, funnelResponse] = await Promise.all([
        apiGet("/intelligence/scan"),
        apiGet("/intelligence/events?limit=80"),
        apiGet("/analytics/summary"),
        apiGet("/intelligence/funnel?limit=120"),
      ]);

      if (scanResponse?.status !== "busy") {
        if (scanResponse?.status === "ok" && Array.isArray(scanResponse.results)) {
          setScanData(scanResponse);
        }
      }

      if (Array.isArray(eventsResponse)) {
        setEvents(eventsResponse);
      } else if (Array.isArray(eventsResponse?.items)) {
        setEvents(eventsResponse.items);
      } else if (Array.isArray(eventsResponse?.events)) {
        setEvents(eventsResponse.events);
      }

      setAnalytics(analyticsResponse);
      setFunnel(funnelResponse);
    } finally {
      loadingRef.current = false;
      setLoading(false);
    }
  }

  useVisiblePolling(loadScan, 10000);

  const results = Array.isArray(scanData?.results) ? scanData.results : [];

  const filteredResults = useMemo(() => {
    if (scanStatusFilter === "all") return results;

    return results.filter((item: any) => {
      const status = String(item.status || "").toLowerCase();
      const decision = String(item.decision || "").toLowerCase();

      if (scanStatusFilter === "actionable") {
        return status !== "hold" || decision !== "skip_no_trade_conditions";
      }

      return status === scanStatusFilter;
    });
  }, [results, scanStatusFilter]);

  const importantEvents = useMemo(() => {
    return groupDecisionEvents(
      events.filter((e: any) =>
        IMPORTANT_DECISIONS.includes(e.decision) ||
        BLOCKING_STATUSES.has(String(e.status || "").toLowerCase())
      )
    );
  }, [events]);

  const stats = useMemo(() => {
    const avgConfidence = avg(
      results
        .map((r: any) => Number(r.effective_confidence ?? r.confidence_hint))
        .filter((v: number) => Number.isFinite(v))
    );

    const exposureBlocked = importantEvents.filter(
      (e: any) =>
        e.decision === "active_signal_already_exists" ||
        e.decision === "required_margin_exceeds_free_margin" ||
        e.decision === "max_active_signals_reached" ||
        e.decision === "blocked_active_signal_per_symbol" ||
        e.decision === "blocked_total_margin_limit" ||
        e.decision === "blocked_position_margin_limit" ||
        e.decision === "cluster_direction_cap" ||
        e.decision === "portfolio_direction_cap"
    ).length;

    return {
      total: results.length,
      watch: results.filter((r: any) => r.status === "watch").length,
      hold: results.filter((r: any) => r.status === "hold").length,
      wait: results.filter((r: any) => r.status === "wait").length,
      candidate: results.filter((r: any) => r.status === "candidate").length,

      published: results.filter((r: any) => r.status === "published").length,
      activeSignals: analytics?.active_signals ?? 0,

      blocked: results.filter((r: any) => r.status === "blocked").length,
      // rejected и avgSetup считались и не выводились ни одной карточкой.
      avgConfidence,
      exposureBlocked,
    };
  }, [results, importantEvents]);

  return (
    <AppShell>

        <header className="flex flex-col gap-3 md:flex-row md:items-center md:justify-between">
          <div>
            <h1 className="text-3xl font-bold text-emerald-300">
              Решения робота
            </h1>
            <p className="text-sm text-emerald-100/70">
              Диагностика решений робота по монетам, сетапам, watch-сценариям и ExposureGuard
            </p>
          </div>

          <button
            onClick={loadScan}
            className="flex items-center gap-2 rounded-xl bg-emerald-800 px-4 py-2 font-semibold hover:bg-emerald-700"
          >
            <RefreshCw size={16} />
            {loading ? "Обновление..." : "Обновить"}
          </button>
        </header>

        <section className="grid grid-cols-2 gap-4 md:grid-cols-5">
          <Card title="Символов" value={stats.total} />
          <Card title="Наблюдение" value={stats.watch} />
          <Card title="Ждут" value={stats.hold} />
          <Card title="Пауза" value={stats.wait} />
          <Card title="Кандидаты" value={stats.candidate} />
          <Card title="Опубликовано сканом" value={stats.published} />
          <Card title="Активные сигналы" value={stats.activeSignals} />
          <Card title="Сбои Telegram" value={analytics?.telegram_failed_signals ?? funnel?.signals?.telegram_failed ?? 0} />
          <Card title="Заблокировано" value={stats.blocked} />
          <Card title="Ср. уверенность" value={`${stats.avgConfidence}%`} />
        </section>

        {funnel && <FunnelPanel funnel={funnel} />}

        <section className="rounded-2xl border border-emerald-900 bg-black/30 p-5">
          <div className="mb-4 flex flex-col gap-2 md:flex-row md:items-center md:justify-between">
            <div>
              <h2 className="text-xl font-semibold text-emerald-200">
                Скан по монетам
              </h2>
              <p className="text-xs text-emerald-100/50">
                Текущая картина по каждой монете
              </p>
            </div>

            <div className="flex flex-col gap-2 text-xs text-emerald-100/60 sm:flex-row sm:items-center">
              <span>
                автообновление каждые 10 секунд
                {/* (#scan-cache-2026-09-16) Живой скан пересчитывается не чаще
                    INTEL_SCAN_CACHE_SEC — между пересчётами отдаётся кеш. */}
                {scanData?.cache?.ttl_sec
                  ? ` · скан ${scanData.cache.hit ? `${Math.round(scanData.cache.age_sec)} с назад` : "свежий"}, пересчёт раз в ${Math.round(scanData.cache.ttl_sec)} с`
                  : ""}
                {/* (#scan-watchdog-2026-12-08) Данные старше ~5 минут не выдаём за живые. */}
                {scanData?.cache?.stale ? (
                  <span className="ml-2 rounded-lg border border-amber-500/60 px-2 py-0.5 text-amber-300">
                    скан устарел{scanData.cache.last_error ? ` (${scanData.cache.last_error})` : ""}
                  </span>
                ) : null}
              </span>
              <select
                value={scanStatusFilter}
                onChange={(e) => setScanStatusFilter(e.target.value)}
                className="rounded-xl border border-emerald-800 bg-black/40 px-3 py-2 text-emerald-100 outline-none focus:border-emerald-400"
              >
                <option value="actionable">actionable first</option>
                <option value="all">all statuses</option>
                <option value="published">published</option>
                <option value="opened">opened</option>
                <option value="candidate">candidate</option>
                <option value="wait">wait</option>
                <option value="watch">watch</option>
                <option value="blocked">blocked</option>
                <option value="rejected">rejected</option>
                <option value="hold">hold</option>
              </select>
              <span>показано {filteredResults.length} / {results.length}</span>
            </div>
          </div>

          {/* (#ui-sync-2026-12-05) Таблица вместо 15 больших карточек; клик —
              полная карточка монеты. */}
          <div className="overflow-x-auto">
            <table className="w-full min-w-[860px] text-left text-sm">
              <thead className="text-xs uppercase text-emerald-100/40">
                <tr className="border-b border-emerald-950">
                  <th className="py-2 pr-3">Символ</th>
                  <th className="pr-3">Статус</th>
                  <th className="pr-3">Действие</th>
                  <th className="pr-3">Режим</th>
                  <th className="pr-3 text-right">Уверенность</th>
                  <th className="pr-3 text-right">Сетап</th>
                  <th>Причина</th>
                </tr>
              </thead>
              <tbody>
                {filteredResults.map((r: any) => (
                  <ScanRow key={r.symbol} item={r} open={openSym === r.symbol}
                           onToggle={() => setOpenSym(openSym === r.symbol ? null : r.symbol)} />
                ))}
              </tbody>
            </table>
            {filteredResults.length === 0 && (
              <div className="p-6 text-center text-emerald-100/50">Данных по выбранному фильтру нет</div>
            )}
          </div>
        </section>

        <section className="rounded-2xl border border-emerald-900 bg-black/30 p-5">
          <div className="mb-4 flex flex-col gap-2 md:flex-row md:items-center md:justify-between">
            <div>
              <h2 className="text-xl font-semibold text-emerald-200">
                События решений
              </h2>
              <p className="text-xs text-emerald-100/50">
                Сгруппированные важные решения робота
              </p>
            </div>

            <div className="flex flex-wrap gap-2 text-xs">
              <MiniPill label="events" value={importantEvents.length} />
              <MiniPill label="exposure blocks" value={stats.exposureBlocked} danger />
            </div>
          </div>

          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            {importantEvents.map((e: any) => (
              <EventCard
                key={`${e.symbol}-${e.status}-${e.decision}-${e.action}`}
                event={e}
              />
            ))}

            {importantEvents.length === 0 && (
              <div className="rounded-2xl border border-emerald-950 bg-black/20 p-6 text-center text-emerald-100/50 lg:col-span-2">
                Событий пока нет
              </div>
            )}
          </div>
        </section>
    </AppShell>
  );
}

function FunnelPanel({ funnel }: { funnel: any }) {
  const reasons = Array.isArray(funnel?.diagnosis?.reasons) ? funnel.diagnosis.reasons : [];
  const actions = Array.isArray(funnel?.diagnosis?.actions) ? funnel.diagnosis.actions : [];
  const blockers = Array.isArray(funnel?.events?.top_blockers) ? funnel.events.top_blockers : [];

  return (
    <section className="rounded-2xl border border-amber-700/60 bg-amber-950/20 p-5">
      <div className="mb-4 flex flex-col gap-2 md:flex-row md:items-center md:justify-between">
        <div>
          <h2 className="text-xl font-semibold text-amber-200">
            Воронка: кандидат → публикация
          </h2>
          <p className="text-xs text-amber-100/60">
            Почему кандидаты не доходят до published/open: readonly scan, bot status, production gates, Telegram delivery.
          </p>
        </div>

        <div className="flex flex-wrap gap-2 text-xs">
          <MiniPill label="bot" value={funnel?.bot?.status || "-"} danger={!funnel?.bot?.running} />
          <MiniPill label="ready" value={funnel?.events?.ready_candidates ?? 0} />
          <MiniPill label="active" value={funnel?.signals?.active_like ?? 0} />
          <MiniPill label="tg failed" value={funnel?.telegram_delivery?.failed ?? 0} danger={Number(funnel?.telegram_delivery?.failed || 0) > 0} />
        </div>
      </div>

      <div className="grid gap-4 lg:grid-cols-3">
        <div className="rounded-xl border border-amber-800/50 bg-black/20 p-4 lg:col-span-2">
          <div className="mb-2 text-xs font-semibold uppercase tracking-wide text-amber-200/80">
            Диагноз
          </div>
          <ul className="space-y-2 text-sm text-amber-50/80">
            {reasons.map((reason: string, idx: number) => (
              <li key={`${reason}-${idx}`} className="rounded-lg border border-amber-900/50 bg-black/20 p-3">
                {reason}
              </li>
            ))}
          </ul>
        </div>

        <div className="rounded-xl border border-amber-800/50 bg-black/20 p-4">
          <div className="mb-2 text-xs font-semibold uppercase tracking-wide text-amber-200/80">
            Что делать
          </div>
          <ul className="space-y-2 text-sm text-amber-50/80">
            {actions.map((action: string, idx: number) => (
              <li key={`${action}-${idx}`} className="rounded-lg border border-amber-900/50 bg-black/20 p-3">
                {action}
              </li>
            ))}
          </ul>
        </div>
      </div>

      {blockers.length > 0 && (
        <div className="mt-4 flex flex-wrap gap-2 text-xs">
          {blockers.map((blocker: any) => (
            <span key={blocker.decision} className="rounded-full border border-amber-800/70 bg-black/20 px-3 py-1 text-amber-100/80">
              {blocker.decision}: {blocker.count}
            </span>
          ))}
        </div>
      )}
    </section>
  );
}

function ScanRow({ item, open, onToggle }: { item: any; open: boolean; onToggle: () => void }) {
  const setupScore = item.setup_quality?.final_score ?? item.setup_score;
  return (
    <>
      <tr onClick={onToggle} className={"cursor-pointer border-b border-emerald-950/60 hover:bg-emerald-950/30 " + (open ? "bg-emerald-950/40" : "")}>
        <td className="py-2 pr-3 font-semibold text-emerald-100">{item.symbol}</td>
        <td className="pr-3"><StatusBadge status={item.status} /></td>
        <td className={"pr-3 " + (item.action === "long" ? "text-emerald-300" : item.action === "short" ? "text-red-300" : "text-emerald-100/60")}>{item.action || "—"}</td>
        <td className="pr-3 text-xs text-emerald-100/70">{item.regime || "—"}</td>
        <td className="pr-3 text-right tabular-nums">{item.effective_confidence ?? item.confidence_hint ?? "—"}</td>
        <td className="pr-3 text-right tabular-nums">{setupScore ?? "—"}</td>
        <td className="text-xs text-emerald-100/60">{item.reason || item.decision || ""}</td>
      </tr>
      {open && (
        <tr>
          <td colSpan={7} className="py-3"><ScanCard item={item} /></td>
        </tr>
      )}
    </>
  );
}

function ScanCard({ item }: { item: any }) {
  const scores = item.scores || {};
  const setup = item.setup_quality || {};
  const exposure = item.exposure;
  const plan = item.plan;

  return (
    <article className="rounded-2xl border border-emerald-900 bg-black/30 p-4">
      <div className="mb-4 flex items-start justify-between gap-3">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="text-xl font-bold text-emerald-300">{item.symbol}</h3>
            <StatusBadge status={item.status} />
            {item.grade && <GradeBadge grade={item.grade} />}
          </div>

          <div className="mt-1 text-xs text-emerald-100/50">
            {item.reason || item.decision || "-"}
          </div>
        </div>

        <div className="text-right text-xs text-emerald-100/50">
          <div>age</div>
          <div className="font-semibold text-emerald-200">
            {item.watch_age_minutes != null ? `${item.watch_age_minutes}m` : "-"}
          </div>
        </div>
      </div>

      <div className="grid grid-cols-2 gap-2 text-xs">
        <Metric label="Action" value={item.action || "-"} />
        <Metric label="Regime" value={item.regime || "-"} />
        <Metric label="Confidence" value={item.effective_confidence ?? item.confidence_hint ?? "-"} />
        <Metric label="Setup" value={setup.final_score ?? "-"} />
        <Metric label="Radar" value={item.radar_state || "-"} />
        <Metric label="Escalation" value={item.escalation_state || "-"} />
      </div>

      <div className="mt-4 rounded-xl border border-emerald-950 bg-black/20 p-3">
        <div className="mb-2 text-xs font-semibold text-emerald-300">
          Scores
        </div>

        <div className="grid grid-cols-2 gap-2 text-xs">
          <Score label="Trend" value={scores.trend} />
          <Score label="Momentum" value={scores.momentum} />
          <Score label="Volume" value={scores.volume} />
          <Score label="Structure" value={scores.structure} />
          <Score label="Volatility" value={scores.volatility} />
          <Score label="Total" value={scores.total} />
        </div>
      </div>

      {item.entry_zone && (
        <div className="mt-4 rounded-xl border border-emerald-950 bg-black/20 p-3">
          <div className="mb-2 text-xs font-semibold text-emerald-300">
            Trade Levels
          </div>

          <div className="grid grid-cols-2 gap-2 text-xs">
            <Metric label="Entry" value={`${item.entry_zone[0]} - ${item.entry_zone[1]}`} />
            <Metric label="Stop" value={item.stop_price ?? "-"} />
            <Metric label="TP1" value={item.tp?.tp1 ?? "-"} />
            <Metric label="TP2" value={item.tp?.tp2 ?? "-"} />
          </div>
        </div>
      )}

      {plan && (
        <div className="mt-4 rounded-xl border border-emerald-950 bg-black/20 p-3">
          <div className="mb-2 flex items-center justify-between">
            <div className="text-xs font-semibold text-emerald-300">
              Trade Plan
            </div>
            <PlanBadge valid={plan.is_valid} />
          </div>

          <div className="grid grid-cols-2 gap-2 text-xs">
            <Metric label="Qty" value={plan.qty ?? "-"} />
            <Metric label="Margin" value={fmtUsdt(plan.required_margin)} />
            <Metric label="Net TP1" value={fmtUsdt(plan.net_pnl_tp1)} good />
            <Metric label="Net TP2" value={fmtUsdt(plan.net_pnl_tp2)} good />
            <Metric label="Net Stop" value={fmtUsdt(plan.net_pnl_stop)} danger />
            <Metric label="RR TP2" value={plan.net_rr_tp2 ?? "-"} />
          </div>
        </div>
      )}

      {exposure && (
        <div className="mt-4 rounded-xl border border-emerald-950 bg-black/20 p-3">
          <div className="mb-2 flex items-center justify-between gap-2">
            <div className="text-xs font-semibold text-emerald-300">
              ExposureGuard
            </div>
            <span
              className={`rounded-lg px-2 py-1 text-[11px] font-semibold ${
                exposure.allowed
                  ? "bg-emerald-700 text-white"
                  : "bg-red-800 text-white"
              }`}
            >
              {exposure.allowed ? "allowed" : exposure.reason || "blocked"}
            </span>
          </div>

          <div className="grid grid-cols-2 gap-2 text-xs">
            <Metric label="Used" value={fmtUsdt(exposure.used_margin)} />
            <Metric label="Free" value={fmtUsdt(exposure.free_margin)} />
            <Metric label="Required" value={fmtUsdt(exposure.required_margin)} />
            <Metric label="Active" value={exposure.active_signals_count ?? "-"} />
          </div>
        </div>
      )}

      <div className="mt-4 border-t border-emerald-950 pt-3">
        <div className="mb-2 text-xs font-semibold text-emerald-300">
          Timeframes
        </div>

        <div className="grid grid-cols-1 gap-2">
          {item.timeframes &&
            Object.entries(item.timeframes).map(([tf, ctx]: any) => (
              <TimeframeMini key={tf} tf={tf} ctx={ctx} />
            ))}
        </div>
      </div>

      <div className="mt-4 text-xs text-emerald-100/50">
        Decision:{" "}
        <span className="text-emerald-200">
          {decisionLabel(item.decision || "-")}
        </span>
      </div>

      {item.escalation_reason && (
        <div className="mt-1 text-xs text-emerald-100/50">
          Reason: <span className="text-emerald-200">{item.escalation_reason}</span>
        </div>
      )}
    </article>
  );
}

function EventCard({ event }: { event: any }) {
  const payload = event.payload || {};
  const exposure = payload.exposure;
  const plan = payload.plan;

  return (
    <article className="rounded-2xl border border-emerald-900 bg-black/30 p-4">
      <div className="mb-3 flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="text-lg font-bold text-emerald-300">
              {event.symbol || "-"}
            </h3>
            <StatusBadge status={event.status} />
            {event.count && event.count > 1 && (
              <span className="rounded-lg bg-emerald-950 px-2 py-1 text-xs font-semibold text-emerald-200">
                ×{event.count}
              </span>
            )}
          </div>

          <div className="mt-1 text-xs text-emerald-100/50">
            {formatTime(event.created_at)}
          </div>
        </div>

        <DecisionBadge decision={event.decision || "-"} />
      </div>

      <p className="mb-4 text-sm leading-relaxed text-emerald-100/75">
        {decisionExplanation(event)}
      </p>

      {/* (#system-card-2026-09-12) Событие про весь цикл, а не про монету: у
          него нет ни режима, ни радара, ни уверенности. Торговая сетка давала
          здесь шесть прочерков, а то, ради чего запись пишется, — почему
          молчим и сколько, — не выводилось. */}
      {event.symbol === SYSTEM_SYMBOL ? (
        <SystemEventBody decision={event.decision} payload={payload} />
      ) : (
        <div className="grid grid-cols-2 gap-2 text-xs md:grid-cols-3">
          <Metric label="Action" value={event.action ?? payload.action ?? "-"} />
          <Metric label="Regime" value={event.regime ?? payload.regime ?? "-"} />
          <Metric label="Radar" value={event.radar_state ?? payload.radar_state ?? "-"} />
          <Metric label="Conf" value={event.confidence_hint ?? payload.confidence_hint ?? "-"} />
          <Metric label="Setup" value={event.setup_score ?? payload.setup_quality?.final_score ?? "-"} />
          <Metric label="Age" value={payload.watch_age_minutes ? `${payload.watch_age_minutes}m` : "-"} />
        </div>
      )}

      {/* (#entry-impulse-2026-09-04) Важно не «не прошло N условий», а какое
          семейство блокирует: вооружены kama, di, obv и adx_rising, остальное
          пишется как наблюдение. Отсюда же видно, сняла ли отказ защёлка. */}
      {payload.enforce_reason && (
        <div className="mt-4 rounded-xl border border-emerald-950 bg-black/20 p-3 text-xs">
          <span className="text-emerald-100/50">Условия ТЗ: </span>
          <span className={payload.enforce_reason.startsWith("blocked_by") ? "text-yellow-300" : "text-emerald-300"}>
            {payload.enforce_reason}
          </span>
          {payload.adx_delta != null && (
            <span className="ml-2 text-emerald-100/50">
              ADX Δ {Number(payload.adx_delta).toFixed(2)}
            </span>
          )}
          <ImpulseLatchLine latch={payload.impulse_latch} />
        </div>
      )}

      {plan && (
        <div className="mt-4 rounded-xl border border-emerald-950 bg-black/20 p-3">
          <div className="mb-2 text-xs font-semibold text-emerald-300">
            Plan Snapshot
          </div>

          <div className="grid grid-cols-2 gap-2 text-xs">
            <Metric label="Margin" value={fmtUsdt(plan.required_margin)} />
            <Metric label="RR TP2" value={plan.net_rr_tp2 ?? "-"} />
            <Metric label="Net TP2" value={fmtUsdt(plan.net_pnl_tp2)} good />
            <Metric label="Net Stop" value={fmtUsdt(plan.net_pnl_stop)} danger />
          </div>
        </div>
      )}

      {exposure && (
        <div className="mt-4 rounded-xl border border-emerald-950 bg-black/20 p-3">
          <div className="mb-2 text-xs font-semibold text-emerald-300">
            Exposure
          </div>

          <div className="grid grid-cols-2 gap-2 text-xs">
            <Metric label="Used" value={fmtUsdt(exposure.used_margin)} />
            <Metric label="Free" value={fmtUsdt(exposure.free_margin)} />
            <Metric label="Required" value={fmtUsdt(exposure.required_margin)} />
            <Metric label="Active" value={exposure.active_signals_count ?? "-"} />
          </div>
        </div>
      )}
    </article>
  );
}

function Card({ title, value }: { title: string; value: any }) {
  return (
    <div className="rounded-2xl border border-emerald-900 bg-black/30 p-5">
      <div className="text-sm text-emerald-100/60">{title}</div>
      <div className="mt-2 text-2xl font-bold text-emerald-200">{value}</div>
    </div>
  );
}

function SystemEventBody({ decision, payload }: { decision: string; payload: any }) {
  const resumed = decision === "loop_resumed" || decision === "scan_candidates_resumed";
  const blockers: string[] = Array.isArray(payload.blockers) ? payload.blockers : [];
  const found: any[] = Array.isArray(payload.found) ? payload.found : [];

  return (
    <div className="space-y-3 text-xs">
      <div className="grid grid-cols-2 gap-2 md:grid-cols-3">
        {resumed ? (
          <>
            {/* У возобновления held_sec — длительность закончившегося молчания. */}
            <Metric label="Молчание длилось" value={formatHeld(payload.held_sec)} />
            <Metric label="Причина была" value={payload.after_skip ? decisionLabel(payload.after_skip) : "-"} />
          </>
        ) : (
          <>
            <Metric label="Держится" value={formatHeld(payload.held_sec)} danger={Number(payload.held_sec) >= 3600} />
            <Metric label="Запись" value={payload.repeat ? "пульс, причина та же" : "начало"} />
          </>
        )}

        {payload.symbols != null && (
          <Metric label="Одобрено за проход" value={`${payload.approved ?? 0} из ${payload.symbols}`} />
        )}

        {decision === "loop_skip_live_balance" && (
          <>
            <Metric label="Капитал робота" value={payload.capital_usdt == null ? "не прочитан" : `${payload.capital_usdt} USDT`} danger />
            <Metric label="Счета" value={(payload.accounts || []).join(", ") || "-"} />
          </>
        )}

        {decision === "loop_skip_live_safety" && (
          <>
            <Metric label="Дневной убыток" value={`${payload.daily_loss_pct ?? "-"}% из ${payload.max_daily_loss_pct ?? "-"}%`} danger />
            <Metric label="Сделок сегодня" value={`${payload.trades_today ?? "-"} из ${payload.max_trades_per_day ?? "-"}`} />
            <Metric label="Kill switch" value={payload.kill_switch_enabled ? (payload.kill_switch_reason || "включён") : "выключен"} danger={!!payload.kill_switch_enabled} />
          </>
        )}

        {decision === "loop_skip_exchange_switch" && (
          <>
            <Metric label="Неактивная биржа" value={String(payload.inactive_exchange || "-").toUpperCase()} />
            {/* (#manual-orders-2026-09-16) Блокируют только ордера робота; ручные
                ордера и позиции владельца — для справки. */}
            <Metric label="Ордеров робота" value={`${payload.open_orders ?? 0}`} danger />
            <Metric label="Ручных ордеров / позиций" value={`${payload.manual_orders ?? 0} / ${payload.open_positions ?? 0}`} />
          </>
        )}
      </div>

      {payload.by_symbol && <ScanSkipsBySymbol bySymbol={payload.by_symbol} />}

      {blockers.length > 0 && (
        <div className="rounded-xl border border-yellow-900/60 bg-black/20 p-3">
          <div className="mb-1 text-emerald-100/50">Блокеры</div>
          <ul className="list-disc space-y-1 pl-4 text-yellow-200">
            {blockers.map((b, i) => <li key={`${b}-${i}`}>{b}</li>)}
          </ul>
        </div>
      )}

      {found.length > 0 && (
        <div className="rounded-xl border border-yellow-900/60 bg-black/20 p-3">
          <div className="mb-1 text-emerald-100/50">
            Ордера робота на {String(payload.inactive_exchange || "неактивной бирже").toUpperCase()} — разобрать руками
          </div>
          <ul className="space-y-1 text-yellow-200">
            {found.map((f, i) => (
              <li key={`${f?.id ?? i}`}>
                {f?.kind === "order" ? "ордер" : "позиция"} {f?.symbol || f?.raw || "-"} {f?.side || ""}{" "}
                {f?.size_unknown ? "(размер не отдан биржей — возможно ложное срабатывание)" : f?.size ?? ""}
              </li>
            ))}
          </ul>
        </div>
      )}

      {payload.error && (
        <div className="text-emerald-100/50">Ошибка проверки: {String(payload.error)}</div>
      )}
    </div>
  );
}

// Почему каждый символ не дошёл до одобрения: одинаковые причины собираются
// в строку, числа из скобок (range_pos_long_too_high(0.72>0.60)) остаются у символа.
function ScanSkipsBySymbol({ bySymbol }: { bySymbol: Record<string, string> }) {
  const groups = new Map<string, { stage: string; code: string; items: { symbol: string; detail: string; raw: string }[] }>();

  for (const [symbol, raw] of Object.entries(bySymbol || {})) {
    const text = String(raw || "");
    const cut = text.indexOf(":");
    const stage = cut >= 0 ? text.slice(0, cut) : text;
    const rest = cut >= 0 ? text.slice(cut + 1) : "";
    const paren = rest.indexOf("(");
    const code = paren >= 0 ? rest.slice(0, paren) : rest;
    const detail = paren >= 0 ? rest.slice(paren) : "";
    const key = `${stage}:${code}`;
    if (!groups.has(key)) groups.set(key, { stage, code, items: [] });
    groups.get(key)!.items.push({ symbol: symbol.replace("/USDT", ""), detail, raw: text });
  }

  const rows = Array.from(groups.values()).sort((a, b) => b.items.length - a.items.length);
  if (rows.length === 0) return null;

  return (
    <div className="rounded-xl border border-emerald-950 bg-black/20 p-3">
      <div className="mb-2 text-emerald-100/50">Почему нет кандидатов</div>
      <div className="space-y-2">
        {rows.map((g) => (
          <div key={`${g.stage}:${g.code}`} className="flex flex-wrap items-center gap-2">
            <span className="rounded-md bg-emerald-950 px-2 py-0.5 text-emerald-300">
              {SCAN_STAGE_LABELS[g.stage] || g.stage}
            </span>
            {g.code && <span className="text-emerald-100/80">{g.code}</span>}
            <span className="text-emerald-100/40">×{g.items.length}</span>
            <span className="flex flex-wrap gap-1">
              {g.items.map((it) => (
                <span key={it.symbol} title={it.raw} className="rounded border border-emerald-900 px-1.5 text-emerald-200">
                  {it.symbol}{it.detail && <span className="text-emerald-100/50"> {it.detail}</span>}
                </span>
              ))}
            </span>
          </div>
        ))}
      </div>
    </div>
  );
}

function Metric({
  label,
  value,
  good,
  danger,
}: {
  label: string;
  value: any;
  good?: boolean;
  danger?: boolean;
}) {
  const valueClass = danger
    ? "text-red-300"
    : good
      ? "text-emerald-300"
      : "text-emerald-100";

  return (
    <div className="rounded-lg border border-emerald-950 bg-black/20 p-2">
      <div className="text-[11px] text-emerald-100/45">{label}</div>
      <div className={`mt-1 break-words font-semibold ${valueClass}`}>
        {value === null || value === undefined || value === "" ? "-" : String(value)}
      </div>
    </div>
  );
}

function Score({ label, value }: { label: string; value: any }) {
  return (
    <div className="flex items-center justify-between gap-2 border-b border-emerald-950 py-1">
      <span className="text-emerald-100/50">{label}</span>
      <span className="font-semibold text-emerald-100">
        {value ?? "-"}
      </span>
    </div>
  );
}

function TimeframeMini({ tf, ctx }: { tf: string; ctx: any }) {
  return (
    <div className="rounded-lg border border-emerald-950 bg-black/20 p-2 text-xs">
      <div className="mb-1 flex items-center justify-between">
        <span className="font-bold text-emerald-300">{tf}</span>
        <span className="text-emerald-100/60">
          RSI {ctx?.rsi14 ?? "-"}
        </span>
      </div>

      <div className="grid grid-cols-3 gap-1 text-[11px]">
        <Tiny label="Trend" value={ctx?.trend} />
        <Tiny label="Mom" value={ctx?.momentum} />
        <Tiny label="Vol" value={ctx?.volume_state} />
      </div>
    </div>
  );
}

function Tiny({ label, value }: { label: string; value: any }) {
  return (
    <div>
      <div className="text-emerald-100/40">{label}</div>
      <div className="truncate text-emerald-100">{value || "-"}</div>
    </div>
  );
}

function MiniPill({
  label,
  value,
  danger,
}: {
  label: string;
  value: any;
  danger?: boolean;
}) {
  return (
    <span
      className={`rounded-lg px-2 py-1 font-semibold ${
        danger ? "bg-red-900 text-red-100" : "bg-emerald-950 text-emerald-200"
      }`}
    >
      {label}: {value}
    </span>
  );
}

function StatusBadge({ status }: { status: string }) {
  const cls =
    status === "candidate"
      ? "bg-emerald-500 text-black"
      : status === "published"
        ? "bg-emerald-600 text-white"
        : status === "watch"
          ? "bg-cyan-700 text-white"
          : status === "wait"
            ? "bg-yellow-500 text-black"
            : status === "hold"
              ? "bg-yellow-700 text-black"
              : status === "rejected"
                ? "bg-red-800 text-white"
                : status === "blocked"
                  ? "bg-red-700 text-white"
                  : status === "error"
                    ? "bg-red-950 text-red-100"
                    : "bg-emerald-950 text-emerald-200";

  return (
    <span className={`rounded-lg px-2 py-1 text-xs font-semibold ${cls}`}>
      {status || "-"}
    </span>
  );
}


function PlanBadge({ valid }: { valid: boolean }) {
  return (
    <span
      className={`rounded-lg px-2 py-1 text-[11px] font-semibold ${
        valid ? "bg-emerald-700 text-white" : "bg-red-800 text-white"
      }`}
    >
      {valid ? "valid" : "invalid"}
    </span>
  );
}

function decisionLabel(code: string | null | undefined) {
  const map: Record<string, string> = {
    ready_to_publish: "Готов к публикации",
    published_signal_created: "Сигнал создан",
    published_by_priority_queue: "Опубликован (priority queue)",
    signal_published: "Сигнал опубликован",

    priority_queue_wait_next_scan: "Отложен (следующий скан)",
    deferred_by_scan_limit: "Отложен (лимит скана)",

    active_signal_already_exists: "Активный сигнал уже существует",

    wait_better_entry_rr: "Ждём лучший вход по RR",
    candidate_but_wait_confirmation: "Ждём подтверждение",

    net_rr_too_low: "RR ниже минимума",
    required_margin_exceeds_balance: "Недостаточно баланса",
    required_margin_exceeds_free_margin: "Недостаточно свободной маржи",
    max_active_signals_reached: "Лимит активных сигналов",
    trade_plan_rejected: "TradePlan отклонил",

    setup_quality_too_low: "Слабый сетап",
    quality_grade_too_low: "Grade ниже порога",
    grade_c_learning_only: "Grade C — только обучение",
    grade_c_blocked_before_signal_create: "Grade C заблокирован",

    watch_long: "Watch LONG",
    watch_short: "Watch SHORT",
    watch_expired: "Watch истёк",
    watch_cooldown: "Watch cooldown",

    symbol_cooldown_losing_streak: "Cooldown: серия убытков",
    symbol_cooldown_failed_setup_streak: "Cooldown: failed setup серия",
    symbol_negative_expectancy_blocked: "Заблокирован: отрицательное матожидание",
    symbol_weak_reduce_risk: "Слабый символ: риск снижен",
    reentry_cooldown_active: "Cooldown повторного входа",
    // (#reentry-adverse-price-2026-07-25) Второй контур: таймер истёк, но вход
    // был бы ХУЖЕ прошлого выхода внутри чурн-зоны (round-trip дважды за тот же сетап).
    reentry_adverse_price: "Перезаход по худшей цене (чурн)",

    skip_no_trade_conditions: "Нет условий",
    short_candidate_but_shorts_disabled: "Short отключён",
    learning_setup_too_low: "Сетап ниже порога обучения",
    learning_wait_more_confirmation: "Ждём подтверждение сетапа",

    // === Новые коды (синхронизация с правками бэка) ===
    // lifecycle / выходы
    breakeven_lock: "Безубыток-замок",
    scalp_breakeven_lock: "Скальп: безубыток-замок",
    trend_capture_band: "Трендовая фиксация (полоса MFE)",
    adaptive_post_tp1_stop: "Трейл после TP1",
    trend_trailing_stop: "Трейл по тренду",
    adaptive_trailing_stop: "Адаптивный трейл",
    wide_stop_tp2_guard: "Защита TP2 (широкий стоп)",
    tp1_reached: "TP1 достигнут",

    // performance guard
    symbol_near_breakeven_mild_reduce: "У безубытка: лёгкое снижение риска",
    symbol_gives_back_profit_reduce_risk: "Отдаёт прибыль: риск снижен",

    // trade plan / экономика
    tp1_net_pnl_below_min_usdt: "Net TP1 ниже минимума",

    // production gate (RR / качество)
    b_rr_tp1_too_low: "RR TP1 ниже порога",
    a_rr_tp1_too_low: "RR TP1 ниже порога",
    a_plus_rr_tp1_too_low: "RR TP1 ниже порога",
    b_rr_tp2_too_low: "RR TP2 ниже порога",
    a_rr_tp2_too_low: "RR TP2 ниже порога",
    a_plus_rr_tp2_too_low: "RR TP2 ниже порога",
    b_setup_too_weak: "Сетап слабый",
    a_setup_too_weak: "Сетап слабый",
    a_plus_setup_too_weak: "Сетап слабый",
    b_confidence_too_low: "Confidence ниже порога",
    a_confidence_too_low: "Confidence ниже порога",
    a_plus_confidence_too_low: "Confidence ниже порога",
    b_priority_too_low: "Priority ниже порога",
    b_passed: "Прошёл gate (B)",
    a_passed: "Прошёл gate (A)",
    a_plus_passed: "Прошёл gate (A+)",

    // depth gate (под-причины из payload.reason; могут иметь :значение)
    depth_cvd_against_short: "Поток против шорта (CVD)",
    depth_cvd_against_long: "Поток против лонга (CVD)",
    depth_spread_too_wide: "Спред слишком широкий",
    depth_no_ask_pressure: "Нет давления ask",
    depth_no_bid_support: "Нет поддержки bid",

    // exhaustion guard / reversal (структурный аудит)
    trend_exhaustion_short_into_support: "Истощение: не шортим поддержку",
    trend_exhaustion_long_into_resistance: "Истощение: не лонгуем сопротивление",
    reversal_long_from_support: "Лонг на развороте от поддержки",
    watch_long_escalated_to_candidate: "Watch LONG → кандидат",
    watch_short_escalated_to_candidate: "Watch SHORT → кандидат",

    // === (#ui-audit-2026-09-03) Коды, которые лента показывала СЫРЫМИ ===
    // Все до одного встречаются в боевых выгрузках. Причина не в том, что о
    // них забыли: их коды несут деталь прямо в строке (см. normalizeDecision),
    // а поиск шёл точным совпадением — ярлык не мог найтись в принципе.

    // anti-chop: веер EMA и путь для молодого тренда
    anti_chop_no_trend: "Чоп: тренда по стороне нет",
    anti_chop_young_trend_pass: "Молодой тренд: пропущен мимо веера",

    // выравнивание со старшим ТФ
    htf_against_long_4h_down: "4h вниз — лонг не берём",
    htf_against_short_4h_up: "4h вверх — шорт не берём",

    // положение в диапазоне
    range_pos_long_too_high: "Лонг в верхней части диапазона",
    range_pos_short_too_low: "Шорт в нижней части диапазона",

    // тайминг входа на исполнительном ТФ
    entry_timing_buying_top: "Не покупаем вершину",
    entry_timing_shorting_bottom: "Не шортим дно",

    // перегрев/перепроданность старшего ТФ
    trend_htf_overheat_veto: "Перегрев HTF — вход запрещён",
    trend_htf_overheat_late_entry: "Перегрев HTF — поздний вход",
    trend_htf_oversold_veto: "Перепроданность HTF — вход запрещён",
    trend_htf_oversold_late_entry: "Перепроданность HTF — поздний вход",

    // достижимость цели и экономика
    tp2_reached_too_rarely: "TP2 достигается слишком редко",
    momentum_aligned_late_entry: "Импульс уже по тренду — поздний вход",
    target_below_stop: "Цель ближе стопа — сделка не оплачивает риск",
    target_below_stop_shadow: "Цель ближе стопа (тень)",
    plan_negative_on_market_paths: "План в минусе на реальном ходе цены после похожих входов",
    net_rr_blended_too_low: "RR (смешанный) ниже минимума",
    // ExposureGuard: однонаправленные позиции — одна ставка с плечом.
    cluster_direction_cap: "Лимит одного направления у движка",
    portfolio_direction_cap: "Портфельный лимит одного направления",
    entry_zone_support_too_far: "Опора слишком далеко от рынка",

    // стакан и дедуп
    blocked_depth_gate: "Заблокирован стаканом",
    // (#decision-allowlist-2026-09-07) Кода не было ни в списке важных, ни в
    // карте ярлыков — при том, что сейчас это самая частая причина отказа.
    tz_entry_conditions: "Условия ТЗ не пройдены",
    blocked_by_ml: "Заблокирован ML",
    blocked_post_loss_cooldown: "Пауза после убытка",
    position_opened: "Позиция открыта",
    position_already_open: "Позиция уже открыта",
    signal_expired: "Сигнал истёк",
    blocked_active_signal_per_symbol: "По символу уже есть активный сигнал",

    // (#loop-skip-visibility-2026-09-04) Простой самого цикла. До этого три
    // пути пропуска писали только в лог Render, и остановка на 5.5 часа
    // выглядела на экранах как работающая система с пустой лентой.
    loop_skip_exchange_switch: "⛔ Цикл стоит: гейт переключения биржи",
    loop_skip_live_safety: "⛔ Цикл стоит: предохранитель live-safety",
    loop_skip_live_balance: "⛔ Цикл стоит: баланс счёта не прочитан или пуст",
    loop_skip_validation_gates: "⛔ Цикл стоит: гейты готовности к live",
    loop_resumed: "▶ Цикл возобновил работу",
    // (#scan-visibility-2026-09-05) Вторая ось молчания: цикл работает, шаги
    // делаются, но ни один символ не дошёл до одобрения. 04.09 лента молчала
    // так семь часов и читалась как остановка робота.
    scan_no_candidate: "😴 Ни одного кандидата за проход",
    scan_candidates_resumed: "▶ Кандидаты снова появились",

    // качество сетапа (learning-контур)
    setup_confirmed: "Сетап подтверждён",
    learning_setup_approved: "Сетап одобрен (обучение)",
    learning_setup_strong_score: "Сильный сетап (обучение)",
    learning_trend_continuation_approved: "Продолжение тренда одобрено",
    weak_volume_block_applied: "Слабый объём — штраф применён",
  };

  if (!code) return "-";

  // (#ui-audit-2026-09-03) Часть кодов несёт деталь прямо в строке:
  //   anti_chop_no_trend(fan_atr=-0.61<0.80)
  //   range_pos_long_too_high(0.86>0.60)
  //   depth_spread_too_wide:0.122>0.12
  // Поиск точным совпадением такие коды не находил НИКОГДА — включая уже
  // заведённые depth_*, у которых в комментарии прямо написано «могут иметь
  // :значение». Ярлыки были, а совпадение не наступало: тихий отказ, страница
  // просто показывала машинный идентификатор.
  // (#close-reason-labels-2026-09-07) Исходы сделки подписаны в общем модуле —
  // том же, что читает журнал сигналов. Без этого фолбэка `stop_loss`,
  // `tp2_reached` и `position_opened` стояли в белом списке, но выводились
  // машинным кодом: фолбэк здесь — сам код, а собственного ярлыка у них не было.
  const { base, detail } = normalizeDecision(code);
  const label = map[code] || map[base] || CLOSE_REASON_LABELS[base] || base;
  return detail ? `${label} · ${detail}` : label;
}

/** Отделяет базовый код от детали: `code(деталь)` или `code:деталь`. */
function normalizeDecision(code: string): { base: string; detail: string } {
  const raw = String(code);
  const i = raw.search(/[:(]/);
  if (i < 0) return { base: raw, detail: "" };
  let detail = raw.slice(i + 1).trim();
  if (detail.endsWith(")")) detail = detail.slice(0, -1);
  return { base: raw.slice(0, i).trim(), detail };
}

function DecisionBadge({ decision: rawDecision }: { decision: string }) {
  // (#ui-audit-2026-09-03) Цвет бейджа тоже сравнивался точной строкой — коды с
  // деталью в скобках не попадали ни в одну ветку и красились «нейтральным» по
  // умолчанию. Блокирующее решение выглядело как обычное.
  const decision = normalizeDecision(rawDecision).base;
  const cls =
    decision === "ready_to_publish" ||
    decision === "published_signal_created" ||
    decision === "breakeven_lock" ||
    decision === "tp1_reached" ||
    decision === "b_passed" ||
    decision === "a_passed" ||
    decision === "a_plus_passed"
      ? "bg-emerald-500 text-black"
      : decision === "wait_better_entry_rr" ||
          decision === "net_rr_too_low" ||
          decision === "b_rr_tp1_too_low" ||
          decision === "a_rr_tp1_too_low" ||
          decision === "a_plus_rr_tp1_too_low" ||
          decision === "b_rr_tp2_too_low" ||
          decision === "a_rr_tp2_too_low" ||
          decision === "a_plus_rr_tp2_too_low" ||
          decision === "tp1_net_pnl_below_min_usdt"
        ? "bg-orange-600 text-white"
        : decision === "active_signal_already_exists"
          ? "bg-blue-700 text-white"
          : decision === "required_margin_exceeds_balance" ||
              decision === "required_margin_exceeds_free_margin" ||
              decision === "max_active_signals_reached"
            ? "bg-orange-800 text-white"
            : decision === "candidate_but_wait_confirmation"
              ? "bg-yellow-500 text-black"
              : decision === "watch_long" || decision === "watch_short"
                ? "bg-cyan-700 text-white"
                : decision === "watch_cooldown"
                  ? "bg-purple-700 text-white"
                  : decision === "quality_grade_too_low" ||
                      decision === "setup_quality_too_low" ||
                      decision === "short_candidate_but_shorts_disabled"
                    ? "bg-red-700 text-white"
                    : decision === "skip_no_trade_conditions"
                      ? "bg-emerald-950 text-emerald-200"
                      : "bg-slate-700 text-white";

  return (
    // Бейдж компактный: показываем короткий ярлык без детали, а полный код с
    // деталью отдаём в подсказку — иначе чип растянется на пол-строки.
    <span
      className={`rounded-lg px-2 py-1 text-xs font-semibold ${cls}`}
      title={String(rawDecision)}
    >
      {decisionLabel(decision)}
    </span>
  );
}

function formatHeld(seconds: any) {
  const value = Number(seconds);
  if (!Number.isFinite(value) || value <= 0) return "только началось";
  if (value < 60) return `${Math.round(value)} с`;
  if (value < 3600) return `${Math.round(value / 60)} мин`;
  const hours = Math.floor(value / 3600);
  const minutes = Math.round((value % 3600) / 60);
  return minutes ? `${hours} ч ${minutes} мин` : `${hours} ч`;
}


function formatTime(value: string | null | undefined) {
  if (!value) return "-";

  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return value;

  return d.toLocaleString("ru-RU", {
    day: "2-digit",
    month: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

function fmtUsdt(value: any) {
  if (value === null || value === undefined || value === "") return "-";

  const n = Number(value);
  if (!Number.isFinite(n)) return String(value);

  return `${n.toFixed(4)} USDT`;
}

function avg(values: number[]) {
  if (!values.length) return 0;
  return Number((values.reduce((sum, v) => sum + v, 0) / values.length).toFixed(2));
}

function decisionExplanation(e: any) {
  const decision = e?.decision;
  const payload = e?.payload || {};
  const plan = payload?.plan;

  if (decision === "ready_to_publish") {
    return "Сигнал прошёл фильтры качества и TradePlan. Можно публиковать.";
  }

  if (decision === "published_signal_created" || decision === "signal_published") {
    return "Робот создал и опубликовал сигнал.";
  }

  if (decision === "required_margin_exceeds_balance") {
    return `TradePlan отклонил: требуемая маржа ${plan?.required_margin ?? "-"} USDT превышает доступный баланс или буфер.`;
  }

  if (decision === "required_margin_exceeds_free_margin") {
    const exposure = payload?.exposure;
    const required = exposure?.required_margin ?? plan?.required_margin;
    const free = exposure?.free_margin;
    const used = exposure?.used_margin;
    const maxAllowed = exposure?.max_allowed_margin;

    return `Публикация заблокирована ExposureGuard: требуется ${required ?? "-"} USDT, свободно ${free ?? "-"} USDT, используется ${used ?? "-"} USDT из лимита ${maxAllowed ?? "-"} USDT.`;
  }

  if (decision === "max_active_signals_reached") {
    const exposure = payload?.exposure;
    return `Публикация заблокирована ExposureGuard: достигнут лимит активных сигналов. Активных сигналов: ${exposure?.active_signals_count ?? "-"}.`;
  }

  if (decision === "wait_better_entry_rr") {
    const rr = plan?.net_rr_tp2;
    const stop = plan?.net_pnl_stop;
    const tp2 = plan?.net_pnl_tp2;

    return `Тренд и сетап есть, но вход сейчас даёт слабый RR. Ждём откат/лучший вход. RR TP2: ${rr ?? "-"}, риск ${stop ?? "-"} USDT, прибыль TP2 ${tp2 ?? "-"} USDT.`;
  }

  if (decision === "active_signal_already_exists") {
    return "Новый сигнал качественный, но по этой монете уже есть активный сигнал. Повторную публикацию блокируем.";
  }

  if (decision === "net_rr_too_low") {
    const rr = plan?.net_rr_tp2;
    const stop = plan?.net_pnl_stop;
    const tp2 = plan?.net_pnl_tp2;

    if (rr !== undefined) {
      return `TradePlan отклонил: RR TP2 = ${rr}, риск ${stop ?? "-"} USDT, прибыль TP2 ${tp2 ?? "-"} USDT.`;
    }

    return "TradePlan отклонил: соотношение риск/прибыль слишком низкое.";
  }

  if (decision === "quality_grade_too_low") {
    const grade = payload?.grade;
    const score = e?.setup_score ?? payload?.setup_quality?.final_score;
    return `Сетап подтверждён, но grade ${grade || "-"} ниже порога публикации. Setup score: ${score ?? "-"}.`;
  }

  if (decision === "setup_quality_too_low") {
    const score = e?.setup_score ?? payload?.setup_quality?.final_score;
    const comment = payload?.setup_quality?.comment;
    return `Качество сетапа недостаточное. Setup score: ${score ?? "-"}${comment ? `, ${comment}` : ""}.`;
  }

  if (decision === "candidate_but_wait_confirmation") {
    const score = e?.setup_score ?? payload?.setup_quality?.final_score;
    return `Есть кандидат, но робот ждёт подтверждение. Setup score: ${score ?? "-"}.`;
  }

  if (decision === "watch_long") {
    const age = payload?.watch_age_minutes;
    return `Робот наблюдает LONG-сценарий. Подтверждения для входа пока нет${age ? `, возраст watch ${age} мин.` : "."}`;
  }

  if (decision === "watch_short") {
    const age = payload?.watch_age_minutes;
    return `Робот наблюдает SHORT-сценарий. Подтверждения для входа пока нет${age ? `, возраст watch ${age} мин.` : "."}`;
  }

  if (decision === "watch_expired") {
    return "Watch-сценарий истёк без подтверждения входа.";
  }

  if (decision === "watch_cooldown") {
    return payload?.reason
      ? `Монета недавно вышла из watch по expiry. Повторный вход временно заблокирован: ${payload.reason}.`
      : "Монета недавно вышла из watch по expiry. Повторный вход временно заблокирован cooldown-фильтром.";
  }

  if (decision === "skip_no_trade_conditions") {
    return "Нет торговых условий: робот не видит качественного кандидата.";
  }

  if (decision === "cluster_direction_cap" || decision === "portfolio_direction_cap") {
    const exposure = payload?.exposure;
    const open = exposure?.cluster_same_dir_count ?? exposure?.portfolio_same_dir_count ?? exposure?.active_signals_count;
    return `Сетап прошёл все гейты, но в ту же сторону уже открыто ${open ?? "-"} позиций${decision === "cluster_direction_cap" ? " этого движка" : " по портфелю"}: коррелированные символы в одну сторону — одна ставка с плечом. Вход откроется, когда одна из позиций закроется.`;
  }

  if (decision === "short_candidate_but_shorts_disabled") {
    return "Найден SHORT-кандидат, но short-сделки отключены текущим режимом.";
  }

  // (#system-card-2026-09-12) События про весь цикл. Без этих веток пояснением
  // был машинный код — fallback ниже отдаёт decision как есть.
  if (decision === "scan_no_candidate") {
    return `Цикл работает, но за проход ни один из ${payload?.symbols ?? "-"} символов не дошёл до одобрения сетапа. Это рынок, а не остановка робота: причины по символам ниже.`;
  }

  if (decision === "scan_candidates_resumed") {
    return "Символы снова доходят до одобрения сетапа — дальше их судьба в событиях по монетам (гейты, план, стакан).";
  }

  if (decision === "loop_resumed") {
    return "Цикл снова делает торговые шаги после простоя.";
  }

  if (decision === "loop_skip_validation_gates") {
    return "Цикл пропускает торговые шаги: live не разрешён гейтами готовности. Открытые позиции ведутся отдельным циклом.";
  }

  if (decision === "loop_skip_exchange_switch") {
    return `На неактивной бирже ${String(payload?.inactive_exchange || "").toUpperCase()} есть открытые ордера робота — новые входы на ${String(payload?.active_exchange || "активной").toUpperCase()} стоят, пока их не разберут руками. Ручные ордера и позиции владельца вход не держат.`;
  }

  if (decision === "loop_skip_live_balance") {
    return "Live: баланс счёта не прочитан (сеть, ключ) или пуст — новые сделки не открываются, бумажный капитал вместо реального не подставляется. Открытые позиции ведутся.";
  }

  if (decision === "loop_skip_live_safety") {
    return "Сработал предохранитель live-safety: новые входы стоят до снятия блокера.";
  }

  return payload?.reason || e?.decision || "-";
}

function groupDecisionEvents(events: any[]) {
  const map = new Map<string, any>();

  for (const event of events || []) {
    const key = [
      event.symbol || "-",
      event.status || "-",
      event.decision || "-",
      event.action || "-",
    ].join("|");

    const existing = map.get(key);

    if (!existing) {
      map.set(key, {
        ...event,
        count: 1,
        first_created_at: event.created_at,
        last_created_at: event.created_at,
      });
      continue;
    }

    existing.count += 1;

    const currentTime = new Date(event.created_at).getTime();
    const existingTime = new Date(existing.created_at).getTime();

    if (!Number.isNaN(currentTime) && !Number.isNaN(existingTime)) {
      if (currentTime > existingTime) {
        map.set(key, {
          ...event,
          count: existing.count,
          first_created_at: existing.first_created_at,
          last_created_at: event.created_at,
        });
      }
    }
  }

  return Array.from(map.values()).sort((a, b) => {
    const at = new Date(a.created_at).getTime();
    const bt = new Date(b.created_at).getTime();

    if (Number.isNaN(at) || Number.isNaN(bt)) return 0;

    return bt - at;
  });
}