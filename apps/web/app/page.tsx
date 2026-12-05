"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import AppShell from "../components/AppShell";
import { apiGet, apiPost } from "../lib/api";
import { BarChart3, Bot, CreditCard, RefreshCw, ShieldCheck, TrendingUp } from "lucide-react";

export default function DashboardPage() {
  const [botState, setBotState] = useState<any>(null);
  const [analytics, setAnalytics] = useState<any>(null);
  const [readiness, setReadiness] = useState<any>(null);
  const [dailyQuality, setDailyQuality] = useState<any>(null);
  const [orderbook, setOrderbook] = useState<any>(null);
  const [mlStats, setMlStats] = useState<any>(null);
  const [grid, setGrid] = useState<any>(null);
  const [gridV2, setGridV2] = useState<any>(null);
  const [funding, setFunding] = useState<any>(null);
  const [loading, setLoading] = useState(false);

  async function loadAll() {
    setLoading(true);
    try {
      const [state, summary, readinessData, dailyData] = await Promise.all([
        apiGet("/bot/state"),
        apiGet("/analytics/summary"),
        apiGet("/system/readiness"),
        apiGet("/analytics/daily-quality-report?hours=24"),
      ]);
      setBotState(state);
      setAnalytics(summary);
      setReadiness(readinessData);
      setDailyQuality(dailyData);
      // depth + ML: не валим дашборд, если движок off / эндпоинт недоступен
      apiGet("/orderbook/state").then(setOrderbook).catch(() => setOrderbook(null));
      apiGet("/ml/outcomes/stats").then(setMlStats).catch(() => setMlStats(null));
      // Три книги: Grid и Funding считаются раздельно — тянем их PnL отдельно, не валим дашборд
      apiGet("/grid/state").then(setGrid).catch(() => setGrid(null));
      // (#ui-sync-2026-12-05) сетка v2 — свои боты; книга Grid = старая + v2
      apiGet("/grid/v2/state").then(setGridV2).catch(() => setGridV2(null));
      apiGet("/funding-arb/summary").then(setFunding).catch(() => setFunding(null));
    } finally {
      setLoading(false);
    }
  }

  async function startBot() {
    await apiPost("/bot/start");
    await loadAll();
  }

  async function stopBot() {
    await apiPost("/bot/stop");
    await loadAll();
  }

  useEffect(() => {
    loadAll();
  }, []);

  const bot = botState?.bot;
  const blockers = readiness?.blockers || [];

  // (#readiness-status-2026-09-07) `ready` — это отсутствие ЖЁСТКИХ блокеров и
  // только. Бэкенд рядом отдаёт `status` с третьим значением `paper_ready` и
  // отдельный список `warnings` (провалы гейтов валидации, сбои Telegram,
  // протухший ML-лог, связность рынка). Карточка сводила всё к READY/BLOCKED и
  // считала одни жёсткие — то есть в бумажном режиме с непустыми
  // предупреждениями показывала зелёное «READY · 0 blockers».
  //
  // Это ровно наш случай: гейт positive_then_negative держится на 55% при
  // пороге 25%, и увидеть это на главной было нельзя.
  const warnings = readiness?.warnings || [];
  const readinessStatus = String(
    readiness?.status || (readiness?.ready ? "ready" : "blocked"),
  );

  // (#sla-without-facts-2026-09-07) Пустое окно доставки — не 100%.
  // `TelegramDeliveryLog.summary` отдаёт sla_pct=100.0, когда доставок не было
  // вовсе, поэтому знаменатель приходится восстанавливать здесь.
  const tgSent = Number(readiness?.telegram_delivery?.sent ?? 0);
  const tgDelivered = tgSent + Number(readiness?.telegram_delivery?.failed ?? 0);

  // Три книги — realized PnL по движкам (раздельные карманы, статистики не смешиваем)
  // (#phantom-fill-2026-07-25) Честный PnL: сырой total_net_pnl_usdt завышен
  // фантомными филлами. Аналитика уже показывала честный, а главная — сырой:
  // два экрана давали два разных числа за один и тот же период.
  const trendPnl = Number(analytics?.total_net_pnl_honest_usdt ?? analytics?.total_net_pnl_usdt ?? 0);
  const gridLegacyPnl = Number(grid?.realized_pnl_usdt ?? 0);
  const gridV2Pnl = Number(gridV2?.totals?.realized_usdt ?? 0);
  const gridPnl = gridLegacyPnl + gridV2Pnl;
  const fundingPnl = Number(funding?.realized_pnl ?? 0);
  const totalPnl = trendPnl + gridPnl + fundingPnl;

  return (
    <AppShell>
      <header className="flex flex-col gap-4 md:flex-row md:items-center md:justify-between">
        <div>
          <h1 className="text-3xl font-bold text-emerald-300">Finmt — панель владельца</h1>
          <p className="mt-2 text-sm text-emerald-100/70">
            Сводка по роботу, прибыли, подпискам и readiness. Детальные операции вынесены в профильные разделы.
          </p>
        </div>

        <div className="flex flex-wrap gap-3">
          <button
            onClick={loadAll}
            className="flex items-center gap-2 rounded-xl bg-emerald-900 px-4 py-2 text-sm font-semibold hover:bg-emerald-800"
          >
            <RefreshCw size={16} />
            {loading ? "Обновление..." : "Обновить"}
          </button>
          <button
            onClick={startBot}
            className="rounded-xl bg-emerald-500 px-4 py-2 text-sm font-bold text-slate-950 hover:bg-emerald-400"
          >
            Start
          </button>
          <button
            onClick={stopBot}
            className="rounded-xl bg-red-500 px-4 py-2 text-sm font-bold text-slate-950 hover:bg-red-400"
          >
            Stop
          </button>
        </div>
      </header>

      {/* Три книги — честный консолидированный PnL по движкам */}
      <section className="rounded-2xl border border-emerald-900 bg-black/30 p-5">
        <div className="mb-3 flex items-center justify-between gap-2">
          <h2 className="text-sm font-semibold uppercase tracking-wide text-emerald-100/50">Три книги · realized PnL</h2>
          <span className="text-xs text-emerald-100/40">движки на раздельных карманах — статистики не смешиваются</span>
        </div>
        <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
          <BookCard title="Тренд" href="/signals" pnl={trendPnl} sub={`${analytics?.total_signals ?? 0} сигналов · WR ${analytics?.winrate_honest ?? analytics?.winrate ?? 0}%`} />
          {/* (#grid-neutral-churn-2026-07-28) Сетка снова работает: причина
              −5.74 была в холостом обороте (neutral-корзина переворачивалась
              при любом направленном регайме), а не в проигранных сделках. */}
          <BookCard
            title="Grid"
            href="/grid"
            pnl={gridPnl}
            off={!grid && !gridV2}
            sub={
              grid || gridV2
                ? `v2: ${gridV2?.bots?.length ?? 0} работает · ${gridV2?.totals?.closed ?? 0} закрыто (${fmt(gridV2Pnl, 2)}) · старая: ${fmt(gridLegacyPnl, 2)}`
                : "движок выкл/нет данных"
            }
          />
          <BookCard title="Funding" href="/funding" pnl={fundingPnl} off={!funding} sub={funding ? `${funding?.open_positions ?? 0} хеджей · unreal ${fmt(funding?.unrealized_pnl_estimate, 2)}` : "движок выкл/нет данных"} />
          <BookCard title="ИТОГО" pnl={totalPnl} total sub="сумма трёх книг" />
        </div>
      </section>

      <section className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-4">
        <StatCard title="Робот" value={bot?.status || "-"} subtitle={bot?.mode || "-"} icon={<Bot size={18} />} good={bot?.status === "running"} warn={bot?.status !== "running"} />
        <StatCard
          title="Чистый итог (честный)"
          value={`${fmt(trendPnl, 2)} USDT`}
          subtitle={
            (analytics?.phantom_fill_count ?? 0) > 0
              ? `costs ${fmt(analytics?.total_costs_usdt, 2)} · снято +${fmt(analytics?.phantom_fill_overstatement_usdt, 2)} фантомных`
              : `costs ${fmt(analytics?.total_costs_usdt, 2)} USDT`
          }
          icon={<BarChart3 size={18} />}
          good={trendPnl > 0}
          danger={trendPnl < 0}
        />
        <StatCard
          title="Готовность"
          value={readinessStatus.toUpperCase()}
          subtitle={`${blockers.length} blockers · ${warnings.length} warnings`}
          icon={<ShieldCheck size={18} />}
          good={readinessStatus === "ready"}
          warn={readinessStatus === "paper_ready"}
          danger={!readiness?.ready}
        />
        {/* Цвет здесь несёт смысл «хорошо/плохо». `good` стояло константой,
            то есть карточка была зелёной при любой сумме, включая ноль. */}
        <StatCard title="Платежи" value={readiness?.payments?.cash_collected ?? 0} subtitle={`paid ${readiness?.payments?.paid ?? 0}, pending ${readiness?.payments?.pending ?? 0}`} icon={<CreditCard size={18} />} />
      </section>

      {/* Signals и Winrate отсюда убраны: те же два числа стоят двумя рядами
          выше, в подписи книги Trend. Свободная маржа, наоборот, считается на
          каждый вызов /analytics/summary и не показывалась нигде — а это
          единственное число, отвечающее «может ли робот вообще открыть». */}
      <section className="grid grid-cols-2 gap-4 md:grid-cols-3 lg:grid-cols-5">
        <MiniCard title="Активные" value={analytics?.active_signals ?? 0} link="/positions" />
        <MiniCard
          title="Свободная маржа"
          value={`${fmt(analytics?.exposure?.free_margin, 0)} USDT`}
          sub={`из ${fmt(analytics?.exposure?.max_allowed_margin, 0)}`}
          link="/positions"
        />
        <MiniCard
          title="Telegram SLA"
          value={tgDelivered ? `${readiness?.telegram_delivery?.sla_pct ?? "—"}%` : "—"}
          sub={tgDelivered ? `${tgSent} из ${tgDelivered} за 24ч` : "доставок за 24ч не было"}
          link="/health"
        />
        <MiniCard title="Стакан" value={orderbook?.enabled ? (orderbook?.stats?.freshest_age_sec != null ? `LIVE ${Number(orderbook.stats.freshest_age_sec).toFixed(1)}s` : "—") : "OFF"} link="/orderbook" />
        <MiniCard title="Данные ML" value={`${mlStats?.count ?? 0}/${mlStats?.target_for_training ?? 200}`} link="/ml" />
      </section>

      {/* Перечисление блокеров жило здесь и на /health одновременно — один и
          тот же список из readiness.blockers на двух экранах. По правилу от
          28.07 техническое состояние живёт на /health, деньги в /analytics;
          на главной остаётся счётчик со ссылкой. Предупреждения, которые не
          показывались нигде, добавлены туда же, к блокерам. */}

      {dailyQuality && (
        <section className="rounded-2xl border border-emerald-900 bg-black/30 p-5">
          <div className="mb-4 flex items-center justify-between gap-3">
            <div className="flex items-center gap-2">
              <TrendingUp size={18} className="text-emerald-300" />
              <h2 className="text-xl font-semibold text-emerald-200">Качество за сутки</h2>
              <span className={`rounded-lg px-2 py-1 text-xs font-semibold ${dailyQuality.status === "ok" ? "bg-emerald-700 text-white" : "bg-yellow-600 text-black"}`}>
                {dailyQuality.status}
              </span>
            </div>
            <span className="text-xs text-emerald-100/50">24h window</span>
          </div>
          {/* (#report-sample-guard-2026-07-28) Проценты за сутки — это проценты
              от ЕДИНИЦ сделок. При трёх закрытиях winrate принимает только
              значения 0 / 33 / 67 / 100%, и «66.7%» означает «две из трёх», а
              не качество системы. Пока выборки нет, доли гасим до серого и
              подписываем счётом — иначе панель подаёт шум как измерение. */}
          {dailyQuality.sample_sufficient === false && (
            <p className="mb-3 text-xs text-emerald-100/45">
              Закрытий за окно: {dailyQuality.trading?.closed_count ?? 0} — меньше{" "}
              {dailyQuality.min_sample ?? 5}. Доли ниже показаны справочно и в оценку
              состояния не идут.
            </p>
          )}
          <div className="grid grid-cols-2 gap-3 md:grid-cols-4 xl:grid-cols-6">
            <DailyCard label="Net PnL" value={`${fmt(dailyQuality.trading?.net_pnl_honest_usdt ?? dailyQuality.trading?.net_pnl_usdt, 2)} USDT`} good={(dailyQuality.trading?.net_pnl_honest_usdt ?? dailyQuality.trading?.net_pnl_usdt ?? 0) > 0} danger={(dailyQuality.trading?.net_pnl_honest_usdt ?? dailyQuality.trading?.net_pnl_usdt ?? 0) < 0} />
            <DailyCard label="Closed" value={dailyQuality.trading?.closed_count ?? 0} />
            <DailyCard
              label="Winrate"
              value={
                dailyQuality.sample_sufficient === false
                  ? `${dailyQuality.trading?.win_count ?? 0} из ${dailyQuality.trading?.closed_count ?? 0}`
                  : `${dailyQuality.trading?.winrate_pct ?? "-"}%`
              }
              muted={dailyQuality.sample_sufficient === false}
              good={dailyQuality.sample_sufficient !== false && (dailyQuality.trading?.winrate_pct ?? 0) >= 50}
              warn={dailyQuality.sample_sufficient !== false && (dailyQuality.trading?.winrate_pct ?? 100) < 45}
            />
            <DailyCard
              label="Failed Setup"
              value={`${dailyQuality.trading?.failed_setup_share_pct ?? 0}%`}
              muted={dailyQuality.sample_sufficient === false}
              danger={dailyQuality.sample_sufficient !== false && (dailyQuality.trading?.failed_setup_share_pct ?? 0) > 35}
            />
            {/* (#sla-without-facts-2026-09-07) Бэкенд здесь честен: при пустом
                окне он отдаёт sla_pct=null. `?? 100` затирал это отсутствие
                замера выдуманной сотней и красил её зелёным — то есть молчащий
                канал выглядел безупречно доставляющим. */}
            <DailyCard
              label="TG SLA"
              value={dailyQuality.telegram_sla?.sla_pct == null ? "—" : `${dailyQuality.telegram_sla.sla_pct}%`}
              muted={dailyQuality.telegram_sla?.sla_pct == null}
              good={(dailyQuality.telegram_sla?.sla_pct ?? -1) >= 99}
              danger={dailyQuality.telegram_sla?.sla_pct != null && dailyQuality.telegram_sla.sla_pct < 99}
            />
            <DailyCard label="Active" value={dailyQuality.active_signals?.total_active ?? 0} />
          </div>
          {(dailyQuality.issues?.length ?? 0) > 0 && (
            <div className="mt-4 space-y-2">
              {dailyQuality.issues.map((issue: string, i: number) => (
                <div key={i} className="rounded-lg border border-yellow-900/60 bg-yellow-950/20 px-3 py-2 text-sm text-yellow-100">
                  ⚠ {issue}
                </div>
              ))}
            </div>
          )}
        </section>
      )}

      <section className="grid grid-cols-1 gap-4 md:grid-cols-3">
        {/* Панель readiness убрана из /analytics 05.09 — по тому же правилу
            «техническое на /health». Подпись обещала её ещё сутки. */}
        <QuickLink href="/analytics" title="Аналитика прибыли" text="PnL, качество сигналов и разбор по причинам выхода." />
        <QuickLink href="/payments" title="Платежи" text="Создание checkout и подтверждение оплат VIP." />
        <QuickLink href="/health" title="Здоровье системы" text="API, loops, market, Telegram delivery и production blockers." />
      </section>
    </AppShell>
  );
}

function StatCard({ title, value, subtitle, icon, good, warn, danger }: { title: string; value: any; subtitle: string; icon: any; good?: boolean; warn?: boolean; danger?: boolean }) {
  const valueClass = danger ? "text-red-300" : warn ? "text-yellow-300" : good ? "text-emerald-300" : "text-emerald-200";

  return (
    <div className="rounded-2xl border border-emerald-900 bg-black/30 p-5">
      <div className="mb-3 flex items-center justify-between text-emerald-100/60">
        <span className="text-sm">{title}</span>
        {icon}
      </div>
      <div className={`text-2xl font-bold ${valueClass}`}>{value}</div>
      <div className="mt-1 text-xs text-emerald-100/50">{subtitle}</div>
    </div>
  );
}

function BookCard({ title, href, pnl, sub, total, off }: { title: string; href?: string; pnl: number; sub: string; total?: boolean; off?: boolean }) {
  const tone = pnl > 0 ? "text-emerald-300" : pnl < 0 ? "text-red-300" : "text-emerald-200";
  const valueCls = total ? (pnl >= 0 ? "text-emerald-200" : "text-red-200") : tone;
  const sign = pnl > 0 ? "+" : "";
  const box = `rounded-xl border p-4 ${total ? "border-emerald-600 bg-emerald-950/30" : "border-emerald-950 bg-black/20"}`;
  const inner = (
    <>
      <div className="flex items-center justify-between">
        <span className={`text-sm ${total ? "font-bold text-emerald-200" : "text-emerald-100/60"}`}>{title}</span>
        {off && <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-emerald-100/40">off</span>}
      </div>
      <div className={`mt-2 text-2xl font-bold ${valueCls}`}>{sign}{fmt(pnl, 2)} USDT</div>
      <div className="mt-1 text-xs text-emerald-100/50">{sub}</div>
    </>
  );
  return href ? (
    <Link href={href} className={`${box} transition hover:border-emerald-500`}>{inner}</Link>
  ) : (
    <div className={box}>{inner}</div>
  );
}

function MiniCard({ title, value, sub, link }: { title: string; value: any; sub?: string; link: string }) {
  return (
    <Link href={link} className="rounded-2xl border border-emerald-900 bg-black/30 p-5 transition hover:border-emerald-500 hover:bg-emerald-950/30">
      <div className="text-sm text-emerald-100/60">{title}</div>
      <div className="mt-2 text-2xl font-bold text-emerald-200">{value}</div>
      {sub && <div className="mt-1 text-xs text-emerald-100/45">{sub}</div>}
    </Link>
  );
}

function QuickLink({ href, title, text }: { href: string; title: string; text: string }) {
  return (
    <Link href={href} className="rounded-2xl border border-emerald-900 bg-black/30 p-5 transition hover:border-emerald-500 hover:bg-emerald-950/30">
      <div className="text-lg font-semibold text-emerald-200">{title}</div>
      <p className="mt-2 text-sm text-emerald-100/60">{text}</p>
    </Link>
  );
}

function fmt(value: any, digits = 2) {
  const num = Number(value);
  return Number.isFinite(num) ? num.toFixed(digits) : "0.00";
}

function DailyCard({ label, value, good, warn, danger, muted }: { label: string; value: any; good?: boolean; warn?: boolean; danger?: boolean; muted?: boolean }) {
  // (#report-sample-guard-2026-07-28) `muted` — доля посчитана на выборке
  // меньше минимума. Цвет несёт смысл «хорошо/плохо», и красить им шум нельзя:
  // зелёные 66.7% на трёх сделках читаются как достижение.
  const cls = muted
    ? "text-emerald-100/40"
    : danger ? "text-red-300" : warn ? "text-yellow-300" : good ? "text-emerald-300" : "text-emerald-200";
  return (
    <div className="rounded-xl border border-emerald-950 bg-black/20 p-3">
      <div className="text-xs text-emerald-100/50">{label}</div>
      <div className={`mt-1 text-lg font-bold ${cls}`}>{value ?? "-"}</div>
    </div>
  );
}
