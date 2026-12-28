"use client";

import { useRef, useState } from "react";
import AppShell from "../../components/AppShell";
import { apiGet, apiPost } from "../../lib/api";
import { useVisiblePolling } from "../../lib/useVisiblePolling";
import { Activity, Bot, Database, RefreshCw, Radio, ShieldAlert, ShieldCheck, Wifi } from "lucide-react";

export default function HealthPage() {
  const [health, setHealth] = useState<any>(null);
  const [readiness, setReadiness] = useState<any>(null);
  // (#capital-envelopes-2026-08-21) Распределение депозита по контурам.
  const [envelopes, setEnvelopes] = useState<any>(null);
  const [loading, setLoading] = useState(false);
  const [killSwitchSmoke, setKillSwitchSmoke] = useState<any>(null);
  // (#egress-monitor-2026-07-26) Витрина инцидента 26.07: статус-страница
  // платформы показывала «All Systems Operational», пока инстанс не мог
  // достучаться ни до HTX, ни до Kraken. Замеры делаются С САМОГО инстанса.
  const [egress, setEgress] = useState<any>(null);
  const [egressHours, setEgressHours] = useState<string>("24");
  const [diagnostics, setDiagnostics] = useState<any>(null);
  const [diagLoading, setDiagLoading] = useState(false);
  // (#live-preflight-2026-09-16) Проверка счёта перед live — только по кнопке:
  // приватные запросы к бирже не должны идти с автообновлением страницы.
  const [preflight, setPreflight] = useState<any>(null);
  const [preflightLoading, setPreflightLoading] = useState(false);
  const loadingRef = useRef(false);

  async function loadAll() {
    if (loadingRef.current) return;
    loadingRef.current = true;
    setLoading(true);
    try {
      const [healthRes, readinessRes, envelopesRes] = await Promise.all([
        apiGet("/system/health"),
        apiGet("/system/readiness"),
        // Сбой учёта капитала не должен гасить всю страницу здоровья.
        apiGet("/system/capital-envelopes").catch(() => null),
      ]);
      setHealth(healthRes);
      setReadiness(readinessRes);
      if (envelopesRes) setEnvelopes(envelopesRes);
    } finally {
      loadingRef.current = false;
      setLoading(false);
    }
  }

  // Отдельно от 5-секундного поллинга: history читает журнал целиком, гонять
  // это каждые 5 секунд незачем — раз в минуту достаточно.
  async function loadEgress() {
    setEgress(await apiGet(`/system/egress-history?hours=${egressHours}`).catch(() => null));
  }

  // Строго по кнопке. Диагностика делает DNS+TCP+TLS+HTTP по всем хостам с
  // таймаутом 8 с — на автообновлении она бы держала воркер занятым.
  async function runDiagnostics() {
    setDiagLoading(true);
    try {
      // (#okx-satellite-2026-09-02) -all зонды ОБЕ биржи независимо от того,
      // какая сейчас торгует (settings.ACTIVE_EXCHANGE) — видимость нужна
      // заранее, до переключения, а не только после.
      setDiagnostics(await apiGet("/system/exchange-diagnostics-all").catch(() => null));
    } finally {
      setDiagLoading(false);
    }
  }

  async function runPreflight() {
    setPreflightLoading(true);
    try {
      setPreflight(await apiGet("/live/preflight").catch((e: any) => ({ error: String(e?.message || e) })));
    } finally {
      setPreflightLoading(false);
    }
  }

  async function testTelegramOwner() {
    if (!window.confirm("⚠️ Будет отправлен тестовый Telegram alert владельцу.\n\nПродолжить?")) return;
    await apiPost("/system/test-telegram-owner");
    await loadAll();
    alert("Owner Telegram test отправлен");
  }

  async function setKillSwitch(enabled: boolean) {
    const text = enabled
      ? "⚠️ Включить kill switch и остановить робота до ручного отключения?"
      : "Отключить kill switch и разрешить запуск при прохождении safety gates?";
    if (!window.confirm(text)) return;
    await apiPost("/system/kill-switch", { enabled, reason: enabled ? "owner_health_page" : "owner_resume" });
    await loadAll();
  }

  async function runKillSwitchSmoke() {
    if (!window.confirm("Запустить dry-run проверку kill switch? Состояние будет откатано транзакцией.")) return;
    const result = await apiPost("/system/kill-switch-smoke", { reason: "owner_health_page_smoke" });
    setKillSwitchSmoke(result);
    await loadAll();
  }

  useVisiblePolling(loadAll, 5000);
  useVisiblePolling(loadEgress, 60000, {}, [egressHours]);

  const bot = health?.bot;
  const market = readiness?.market_connectivity || health?.market;
  const exchangeReconciliation = readiness?.exchange_reconciliation || health?.exchange_reconciliation || {};
  const loops = health?.loops;
  const delivery = readiness?.telegram_delivery || health?.telegram_delivery || {};
  // /system/readiness is the product go-live source of truth: it includes
  // profit and Telegram SLA gates that /system/health may not treat as blockers.
  const production = readiness || health?.production_readiness || {};
  const liveSafety = readiness?.live_safety || health?.live_safety || {};
  const mlOutcomes = readiness?.ml_outcomes || health?.ml_outcomes || {};
  const fundingArb = readiness?.funding_arb || health?.funding_arb || {};
  const blockers = readiness?.blockers || health?.production_readiness?.blockers || [];
  // (#readiness-status-2026-09-07) /system/readiness возвращает ДВА списка:
  // жёсткие `blockers` и мягкие `warnings` (провалы гейтов валидации, сбои
  // Telegram, протухший ML-лог, связность рынка). Показывались только первые,
  // и вторые не выводились нигде во всём интерфейсе — при пустых блокерах
  // экран говорил «блокеров нет», хотя предупреждения были непусты.
  //
  // В live-режиме бэкенд сам переливает мягкие в жёсткие; отдельный список
  // существует ровно потому, что мы в бумажном.
  const warnings = readiness?.warnings || [];
  // Третье состояние: в бумажном режиме отсутствие жёстких блокеров ещё не
  // «ready». Страница, которая именно за это и отвечает, показывала зелёное
  // «ready · 0 blockers» при непустом списке предупреждений.
  const readinessStatus = String(
    readiness?.status || (production?.ready ? "ready" : "blocked"),
  );

  // (#sla-without-facts-2026-09-07) Пустое окно доставки — не 100%.
  const tgDelivered = Number(delivery?.sent ?? 0) + Number(delivery?.failed ?? 0);
  const tgVipDelivered = Number(delivery?.vip_sent ?? 0) + Number(delivery?.vip_failed ?? 0);

  return (
    <AppShell>
      <header className="flex flex-col gap-4 md:flex-row md:items-center md:justify-between">
        <div>
          <h1 className="text-3xl font-bold text-emerald-300">Здоровье системы</h1>
          <p className="mt-2 text-sm text-emerald-100/70">
            Технический мониторинг: API и фоновые циклы, связность рынка и биржи,
            предохранители live-safety, конверты капитала, исходящая сеть и блокеры go-live.
          </p>
        </div>

        <div className="flex flex-wrap gap-3">
          <button
            onClick={loadAll}
            className="flex items-center gap-2 rounded-xl bg-emerald-800 px-4 py-2 font-semibold hover:bg-emerald-700"
          >
            <RefreshCw size={16} />
            {loading ? "Обновление..." : "Обновить"}
          </button>
          <button
            onClick={testTelegramOwner}
            className="flex items-center gap-2 rounded-xl bg-cyan-700 px-4 py-2 font-semibold hover:bg-cyan-600"
          >
            <Radio size={16} />
            Telegram Test
          </button>
          <button
            onClick={() => setKillSwitch(!liveSafety?.kill_switch_enabled)}
            className={
              liveSafety?.kill_switch_enabled
                ? "flex items-center gap-2 rounded-xl bg-emerald-700 px-4 py-2 font-semibold hover:bg-emerald-600"
                : "flex items-center gap-2 rounded-xl bg-red-700 px-4 py-2 font-semibold hover:bg-red-600"
            }
          >
            <ShieldAlert size={16} />
            {liveSafety?.kill_switch_enabled ? "Resume" : "Kill switch"}
          </button>
          <button onClick={runKillSwitchSmoke} className="flex items-center gap-2 rounded-xl bg-purple-700 px-4 py-2 font-semibold hover:bg-purple-600">
            <ShieldCheck size={16} />
            Kill smoke
          </button>
        </div>
      </header>

      <section className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-6">
        <HealthCard icon={<Database size={18} />} title="API" value={health?.api?.ok ? "online" : "offline"} status={health?.api?.ok ? "good" : "bad"} subtitle={`${health?.api?.env || "-"} / ${health?.api?.mode || "-"}`} />
        <HealthCard icon={<Bot size={18} />} title="Робот" value={bot?.status || "-"} status={bot?.status === "running" ? "good" : "warn"} subtitle={bot?.mode || "-"} />
        <HealthCard icon={<Wifi size={18} />} title="Рынок" value={market?.ok ? "online" : "offline"} status={market?.ok ? "good" : "bad"} subtitle={`${market?.source || "-"} / ${formatNumber(market?.last)}`} />
        {/* (#okx-satellite-2026-09-02) Какая биржа торгует сейчас + не осталось
            ли чего-то открытого на другой (см. exchange_switch_guard).
            Подстановка «htx» при отсутствии поля убрана: торгует OKX, то есть
            умолчание давало прямо неверный ответ на вопрос, ради которого
            карточка и стоит. */}
        <HealthCard
          icon={<Radio size={18} />}
          title="Биржа"
          value={health?.active_exchange ? String(health.active_exchange).toUpperCase() : "—"}
          status={health?.exchange_switch?.safe === false ? "bad" : "good"}
          subtitle={
            health?.exchange_switch?.safe === false
              ? `${health.exchange_switch.inactive_exchange}: открыты ордера робота!`
              : "переключение только вручную"
          }
        />
        <HealthCard
          icon={<ShieldCheck size={18} />}
          title="Готовность"
          value={readinessStatus}
          status={readinessStatus === "ready" ? "good" : production?.ready ? "warn" : "bad"}
          subtitle={`${blockers.length} blockers · ${warnings.length} warnings`}
        />
        <HealthCard icon={<ShieldAlert size={18} />} title="Безопасность live" value={liveSafety?.blocked ? "blocked" : "clear"} status={liveSafety?.blocked ? "bad" : "good"} subtitle={`day loss ${liveSafety?.daily_loss_pct ?? 0}% / max ${liveSafety?.max_daily_loss_pct ?? "-"}%`} />
      </section>

      <section className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-6">
        <Panel title="Фоновые циклы">
          <LoopRow title="Торговый цикл" enabled={loops?.robot_loop?.enabled} created={loops?.robot_loop?.task_created} done={loops?.robot_loop?.task_done} />
          <LoopRow title="Цикл подписок" enabled={loops?.subscription_loop?.enabled} created={loops?.subscription_loop?.task_created} done={loops?.subscription_loop?.task_done} />
          <LoopRow title="Доставка Telegram" enabled={loops?.telegram_delivery_loop?.enabled} created={loops?.telegram_delivery_loop?.task_created} done={loops?.telegram_delivery_loop?.task_done} />
          <LoopRow title="Сверка платежей" enabled={loops?.payment_reconciliation_loop?.enabled} created={loops?.payment_reconciliation_loop?.task_created} done={loops?.payment_reconciliation_loop?.task_done} />
          <LoopRow title="Цикл funding-арбитража" enabled={loops?.funding_arb_loop?.enabled} created={loops?.funding_arb_loop?.task_created} done={loops?.funding_arb_loop?.task_done} />
          {/* (#okx-funding-2026-09-12) Наблюдение ставок HTX/OKX — только чтение,
              идёт и при выключенном арбитраже: без него экономику не по чему считать. */}
          <LoopRow title="Наблюдение ставок (HTX/OKX)" enabled={loops?.funding_observe_loop?.enabled} created={loops?.funding_observe_loop?.task_created} done={loops?.funding_observe_loop?.task_done} />
        </Panel>

        <Panel title="Безопасность live">
          <InfoRow label="Аварийный стоп" value={liveSafety?.kill_switch_enabled ? "enabled" : "disabled"} danger={liveSafety?.kill_switch_enabled} />
          <InfoRow label="24h Net PnL" value={`${liveSafety?.daily_net_pnl_usdt ?? 0} USDT`} danger={(liveSafety?.daily_net_pnl_usdt ?? 0) < 0} />
          <InfoRow label="Убыток за день" value={`${liveSafety?.daily_loss_pct ?? 0}%`} danger={liveSafety?.daily_loss_blocked} />
          <InfoRow label="Лимит убытка за день" value={`${liveSafety?.max_daily_loss_pct ?? "-"}%`} />
          {/* (#max-trades-per-day-2026-07-25) Дневной лимит УБЫТКА не ловит чурн:
              серия мелких перезаходов не пробивает −3%, но выедает депозит
              комиссиями. Второй предохранитель — по числу сделок. */}
          <InfoRow
            label="Сделок за сутки"
            value={
              (liveSafety?.max_trades_per_day ?? 0) > 0
                ? `${liveSafety?.trades_today ?? 0} / ${liveSafety.max_trades_per_day}`
                : `${liveSafety?.trades_today ?? 0} (лимит выключен)`
            }
            danger={liveSafety?.trade_count_blocked}
          />
          {liveSafety?.kill_switch_reason && <InfoRow label="Причина" value={liveSafety.kill_switch_reason} danger={liveSafety?.kill_switch_enabled} />}
          {killSwitchSmoke && <InfoRow label="Проверка" value={killSwitchSmoke?.status === "ok" ? "passed dry-run" : (killSwitchSmoke?.error || "failed")} danger={killSwitchSmoke?.status !== "ok"} />}
        </Panel>

        <Panel title="Исходы для ML">
          <InfoRow label="Статус" value={mlOutcomes?.freshness_status || mlOutcomes?.status || "unknown"} danger={Boolean(mlOutcomes?.stale) || !["ok", "empty"].includes(mlOutcomes?.status)} />
          <InfoRow label="Строк" value={mlOutcomes?.total ?? 0} />
          <InfoRow label="Последняя запись" value={formatDate(mlOutcomes?.latest_logged_at)} danger={Boolean(mlOutcomes?.stale)} />
          <InfoRow label="Возраст" value={mlOutcomes?.latest_age_hours == null ? "-" : `${mlOutcomes.latest_age_hours}h / ${mlOutcomes.latest_age_days ?? "-"}d`} danger={Boolean(mlOutcomes?.stale)} />
          <InfoRow label="Устаревает через" value={`${mlOutcomes?.stale_after_hours ?? 72}h`} />
          <InfoRow label="Ошибки разбора" value={mlOutcomes?.parse_errors ?? 0} danger={(mlOutcomes?.parse_errors ?? 0) > 0} />
          <InfoRow label="Источник" value={shortPath(mlOutcomes?.source_path)} />
        </Panel>

        <Panel title="Telegram delivery 24h">
          {/* `TelegramDeliveryLog.summary` отдаёт sla_pct=100.0, когда доставок
              не было вовсе: знаменателя нет, а сотня печатается. Пока канал
              молчит, это читается как безупречная доставка. */}
          <InfoRow label="SLA" value={tgDelivered ? `${delivery?.sla_pct ?? "-"}%` : "— (доставок не было)"} />
          <InfoRow label="VIP SLA" value={tgVipDelivered ? `${delivery?.vip_sla_pct ?? "-"}%` : "— (доставок не было)"} danger={(delivery?.vip_failed ?? 0) > 0} />
          <InfoRow label="Отправлено" value={delivery?.sent ?? 0} />
          <InfoRow label="VIP отправлено" value={delivery?.vip_sent ?? 0} />
          <InfoRow label="В очереди" value={delivery?.queued ?? 0} danger={(delivery?.queued ?? 0) > 0} />
          <InfoRow label="VIP в очереди" value={delivery?.vip_queued ?? 0} danger={(delivery?.vip_queued ?? 0) > 0} />
          <InfoRow label="На повтор" value={delivery?.retryable ?? 0} danger={(delivery?.retryable ?? 0) > 0} />
          <InfoRow label="Сбои" value={delivery?.failed ?? 0} danger={(delivery?.failed ?? 0) > 0} />
          {delivery?.last_error && <InfoRow label="Последняя ошибка" value={delivery.last_error} danger />}
        </Panel>

        {/* (#memory-probe-2026-09-16) Лимит Render считается по контейнеру; при
            его превышении процесс убивает ядро, и в логах приложения пусто. */}
        <Panel title="Память">
          <InfoRow
            label="Контейнер"
            value={health?.memory?.container_used_mb != null
              ? `${health.memory.container_used_mb} из ${health.memory.container_limit_mb ?? "?"} МБ`
              : "-"}
          />
          <InfoRow
            label="Доля лимита"
            value={health?.memory?.container_used_share != null
              ? `${Math.round(health.memory.container_used_share * 100)}%`
              : "-"}
          />
          <InfoRow label="Пик контейнера, МБ" value={health?.memory?.container_peak_mb ?? "-"} />
          <InfoRow label="Процесс (RSS), МБ" value={health?.memory?.rss_mb ?? "-"} />
          <InfoRow label="Пик процесса, МБ" value={health?.memory?.rss_peak_mb ?? "-"} />
        </Panel>

        {/* (#okx-universe-2026-09-12) Вселенная следует за биржей исполнения. */}
        <Panel title="Вселенная">
          <InfoRow label="Биржа исполнения" value={String(health?.universe?.exchange || "-").toUpperCase()} />
          <InfoRow label="Ключ" value={health?.universe?.source || "-"} />
          <InfoRow label="Символов" value={(health?.universe?.symbols || []).length} />
          <div className="pt-2 text-xs text-emerald-100/60">{(health?.universe?.symbols || []).join(", ") || "-"}</div>
        </Panel>

        <Panel title="Funding-арбитраж HTX">
          <InfoRow label="Статус" value={fundingArb?.enabled ? "enabled" : "disabled"} danger={!fundingArb?.enabled} />
          <InfoRow label="Символы" value={(fundingArb?.symbols || []).join(", ") || "-"} />
          <InfoRow label="Открытые хеджи" value={fundingArb?.open_positions ?? 0} danger={(fundingArb?.open_positions ?? 0) > 0} />
          <InfoRow label="Closed hedges" value={fundingArb?.closed_positions ?? 0} />
          {/* (#funding-periodic-accrual-2026-08-03) Тот же разрез, что и на
              странице Funding Arb. Пока measured_trades = 0, эта цифра посчитана
              по ставке ВХОДА и завышена на 0.25–0.60 на сделку — показывать её
              здесь без пометки значит повторять ту же ошибку в другом месте. */}
          <InfoRow
            label="Реализованный итог"
            value={
              (fundingArb?.measured_trades ?? 0) > 0
                ? `${fundingArb?.realized_pnl ?? 0} USDT`
                : `${fundingArb?.realized_pnl ?? 0} USDT (оценка)`
            }
            danger={(fundingArb?.realized_pnl ?? 0) < 0 || (fundingArb?.measured_trades ?? 0) === 0}
          />
          <InfoRow
            label="Измерено сделок"
            value={`${fundingArb?.measured_trades ?? 0} из ${fundingArb?.closed_positions ?? 0}`}
            danger={(fundingArb?.measured_trades ?? 0) === 0}
          />
          <InfoRow label="Latest scans" value={(fundingArb?.latest_opportunities || []).length} />
        </Panel>

        <Panel title="Market connectivity">
          <InfoRow label="Статус" value={market?.ok ? "ok" : "blocked"} danger={!market?.ok} />
          <InfoRow label="Символ" value={market?.symbol || "-"} />
          <InfoRow label="Last" value={formatNumber(market?.last)} />
          <InfoRow label="Spread" value={market?.spread_pct == null ? "-" : `${market.spread_pct}%`} danger={(market?.spread_pct ?? 0) > 0.75} />
          <InfoRow label="Latency" value={market?.latency_ms == null ? "-" : `${market.latency_ms} ms`} danger={(market?.latency_ms ?? 0) > 5000} />
          <InfoRow label="Источник" value={market?.source || "-"} danger={market?.source === "mock"} />
          {(market?.blockers || []).map((blocker: string, idx: number) => (
            <InfoRow key={idx} label="Breaker" value={blocker} danger />
          ))}
          {market?.error && <InfoRow label="Error" value={market.error} danger />}
        </Panel>

        <Panel title="Exchange reconciliation">
          <InfoRow label="Статус" value={exchangeReconciliation?.status || "unknown"} danger={!exchangeReconciliation?.ok && exchangeReconciliation?.status !== "disabled"} />
          <InfoRow label="Enabled" value={String(Boolean(exchangeReconciliation?.enabled))} danger={Boolean(exchangeReconciliation?.live_enabled) && !exchangeReconciliation?.enabled} />
          {/* (#exchange-reconciliation-2026-09-16) Сверка только live, только
              чтение и только объекты робота: ручные ордера и позиции владельца
              не в счёт. Кеш фонового цикла — страница биржу не дёргает. */}
          <InfoRow label="Проверено" value={exchangeReconciliation?.checked_at ? formatDate(exchangeReconciliation.checked_at) : "—"} />
          <InfoRow label="Позиций робота в live" value={exchangeReconciliation?.counts?.robot_live_positions ?? 0} />
          <InfoRow label="Стопов робота на бирже" value={exchangeReconciliation?.counts?.robot_stops ?? 0} />
          <InfoRow label="Позиций на бирже (всего)" value={exchangeReconciliation?.counts?.exchange_positions ?? 0} />
          {(exchangeReconciliation?.mismatches || []).map((item: any, idx: number) => (
            <InfoRow key={`m${idx}`} label={reconciliationLabel(item?.type)} value={reconciliationValue(item)} danger />
          ))}
          {(exchangeReconciliation?.warnings || []).map((item: any, idx: number) => (
            <InfoRow key={`w${idx}`} label={reconciliationLabel(item?.type)} value={reconciliationValue(item)} />
          ))}
          {exchangeReconciliation?.note && <InfoRow label="Note" value={exchangeReconciliation.note} />}
          {(exchangeReconciliation?.blockers || []).map((blocker: string, idx: number) => (
            <InfoRow key={idx} label="Breaker" value={blocker} danger />
          ))}
          {exchangeReconciliation?.error && <InfoRow label="Error" value={exchangeReconciliation.error} danger />}
        </Panel>
      </section>

      {/* (#live-preflight-2026-09-16) Пуск live = выбрать биржу и переключить
          рубильники. Панель показывает, что этому мешает на счёте и в системе,
          и какие рубильники осталось переключить. Только чтение. */}
      <section className="mt-6">
        <Panel title="Live preflight">
          <div className="flex flex-wrap items-center gap-3 text-sm text-emerald-100/70">
            <button
              onClick={runPreflight}
              className="flex items-center gap-2 rounded-xl bg-emerald-800 px-4 py-2 font-semibold hover:bg-emerald-700"
            >
              <ShieldCheck size={16} />
              {preflightLoading ? "Проверка..." : "Проверить счёт"}
            </button>
            <span>ключи, режим счёта, капитал, ручные ордера на символах робота, гейты — ничего не меняет</span>
          </div>
          {preflight?.error && <InfoRow label="Error" value={preflight.error} danger />}
          {preflight?.checks && (
            <>
              <InfoRow label="Биржа" value={String(preflight.exchange || "-").toUpperCase()} />
              <InfoRow label="Счёт и система" value={preflight.ready ? "готовы" : "есть блокеры"} danger={!preflight.ready} />
              <InfoRow
                label="Осталось переключить"
                value={(preflight.switches_to_flip || []).length ? preflight.switches_to_flip.join(", ") : "ничего"}
              />
              {/* Все рубильники live, а не только оставшиеся: включённое
                  (сверка, стоп на бирже) тоже должно быть видно. */}
              {(preflight.switches || []).map((sw: any) => (
                <InfoRow
                  key={sw.key}
                  label={`${sw.ok ? "✓" : "→"} ${sw.key}`}
                  value={sw.ok ? `${String(sw.current)} — на месте` : `${String(sw.current)} → ${String(sw.required)}`}
                />
              ))}
              {(preflight.checks || []).map((check: any) => (
                <InfoRow
                  key={check.id}
                  label={`${PREFLIGHT_MARK[check.status] || ""} ${check.title}`}
                  value={check.detail || check.status}
                  danger={check.status === "fail"}
                />
              ))}
            </>
          )}
        </Panel>
      </section>

      {/* (#capital-envelopes-2026-08-21) Кто на какую долю депозита претендует.
          До конвертов три контура делили счёт вслепую: направленные 70% +
          арбитраж ~42% (2 хеджа × 10.5% × 2 ноги) + сетка 5% ≈ 117% при
          капитале 950. Связи не было — used_margin() видит только Signal.
          В бумаге безвредно (эквити константа), в live отказ по марже получил
          бы не «лишний» контур, а тот, кто открылся последним. */}
      {envelopes && (
        <section className="rounded-2xl border border-emerald-900/70 bg-emerald-950/10 p-5">
          <div className="mb-4 flex flex-col gap-2 md:flex-row md:items-center md:justify-between">
            <div>
              <h2 className="text-lg font-semibold text-emerald-200">Конверты капитала</h2>
              <p className="mt-1 text-xs text-emerald-100/60">
                У каждого контура своя доля эквити. Доли и конверты — в МАРЖЕ; нотионал
                позиций получается умножением на плечо контура. Превысить конверт нельзя.
                Выключенный и пустой контур отдаёт долю направленным.
              </p>
            </div>
            {/* (#equity-is-margin-2026-09-20) Раньше здесь стояло одно число, и
                оно читалось двояко: «3000» — это депозит или уже сумма под
                управлением? Это КАПИТАЛ, плечо в него не входит. Управляемая
                сумма — экспозиция, и теперь она стоит рядом с формулой. */}
            <div className="text-right text-sm">
              <div className="text-emerald-100/60">
                Эквити <span className="text-emerald-100/40">— капитал, без плеча</span>
              </div>
              <div className="text-xl font-semibold text-emerald-200">
                {formatNumber(envelopes.equity_usdt)} USDT
              </div>
              {envelopes.equity_source && (
                <div className="text-[11px] text-emerald-100/40">{envelopes.equity_source}</div>
              )}
              {envelopes.exposure_usdt != null && (
                <div className="mt-1 text-xs text-emerald-100/60">
                  под управлением{" "}
                  <span className="font-semibold text-emerald-200">
                    {formatNumber(envelopes.exposure_usdt)} USDT
                  </span>
                  <span className="text-emerald-100/40">
                    {" "}= {formatNumber(envelopes.equity_usdt)} × {envelopes.leverage}×
                  </span>
                </div>
              )}
              {/* Потолок-предохранитель режет плечо молча: заказанные 10× без
                  поднятия LIVE_MAX_LEVERAGE дают 5×, и позиции выходят вдвое
                  меньше ожидаемых. */}
              {envelopes.leverage_capped && (
                <div className="mt-1 text-[11px] text-amber-300">
                  FUTURES_LEVERAGE={envelopes.leverage_configured} обрезано потолком
                  LIVE_MAX_LEVERAGE={envelopes.leverage_cap} → действует {envelopes.leverage}×
                </div>
              )}
              {/* Суммарная занятость по ВСЕМ контурам — то, чего раньше не было
                  видно нигде: used_margin() считал только направленные. */}
              <div className="mt-1 text-xs text-emerald-100/50">
                занято {formatNumber(envelopes.used_total_usdt)} USDT
                <span
                  className={
                    envelopes.used_total_pct > 100 ? "ml-1 text-red-300" : "ml-1 text-emerald-100/40"
                  }
                >
                  ({envelopes.used_total_pct}%)
                </span>
              </div>
            </div>
          </div>

          {/* (#no-static-position-size-2026-09-20) Чем ограничен размер ОДНОЙ
              сделки. Пока потолком стояли абсолютные 250 USDT, ответом почти
              всегда был именно кэп — и увидеть это было негде, отчего вопрос
              «почему позиция такого размера» возвращался раз за разом. */}
          {envelopes.trade_size && (
            <div className="mb-4 rounded-xl border border-sky-900/50 bg-sky-950/20 p-3">
              <div className="flex flex-wrap items-baseline justify-between gap-2">
                <span className="text-sm text-emerald-100">Размер одной сделки</span>
                <span className="text-sm">
                  <span className="font-semibold text-emerald-200">
                    до {formatNumber(envelopes.trade_size.usdt)} USDT
                  </span>
                  {envelopes.trade_size.share_of_exposure_pct != null && (
                    <span className="ml-2 text-emerald-100/50">
                      · {envelopes.trade_size.share_of_exposure_pct}% экспозиции
                    </span>
                  )}
                </span>
              </div>
              {/* (#latin-keys-in-json-2026-09-20) Подпись приходит полем label,
                  ключ остаётся латинским: русский текст в ключах словаря
                  разваливается у любого клиента, читающего поток не в UTF-8. */}
              <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-[11px]">
                {(envelopes.trade_size.limits || []).map((row: any) => (
                  <span
                    key={row.key}
                    className={row.binding ? "text-sky-300" : "text-emerald-100/40"}
                  >
                    {row.label}: {row.usdt == null ? "выкл" : formatNumber(row.usdt)}
                    {row.binding && " ← режет"}
                  </span>
                ))}
              </div>
              <div className="mt-1 text-[11px] text-emerald-100/30">
                Размер = минимум из четырёх. Риск-потолок посчитан для типового стопа{" "}
                {envelopes.trade_size.stop_pct_assumed}% — у каждой сделки он свой.
              </div>
            </div>
          )}

          <div className="mb-4 grid grid-cols-2 gap-3 md:grid-cols-4">
            <MiniStat label="Задано всего" value={`${envelopes.configured_total_pct}%`} tone="good" />
            {/* (#money-envelopes-2026-12-28) В 100% входят только контуры с реальными
                деньгами; больше 100% — они обещают больше, чем есть на счёте */}
            <MiniStat
              label="В деньгах"
              value={`${envelopes.money_total_pct ?? envelopes.effective_total_pct}%`}
              tone={(envelopes.money_total_pct ?? envelopes.effective_total_pct) > 100 ? "bad" : "good"}
            />
            <MiniStat
              label="Передано направленным"
              value={`${envelopes.released_pct}%`}
              tone="good"
            />
            {/* Нулевой запас — нет буфера на просадку и комиссии */}
            <MiniStat
              label="Запас"
              value={`${envelopes.reserve_pct}%`}
              tone={envelopes.reserve_pct <= 0 ? "warn" : "good"}
            />
          </div>

          <div className="space-y-2">
            {(envelopes.contours || []).map((c: any) => {
              const usedPct =
                c.used_usdt != null && c.envelope_usdt > 0
                  ? Math.min(100, (c.used_usdt / c.envelope_usdt) * 100)
                  : null;
              return (
                <div key={c.contour} className="rounded-xl border border-emerald-900/50 bg-slate-950/40 p-3">
                  <div className="flex flex-wrap items-baseline justify-between gap-2">
                    <span className="text-sm text-emerald-100">
                      {c.label}
                      {/* деньги — доля входит в 100%; бумага — доля только для расчёта размера */}
                      {c.money != null && (
                        <span
                          className={`ml-2 rounded px-1.5 py-0.5 text-[10px] ${
                            c.money ? "bg-emerald-900/60 text-emerald-200" : "bg-slate-800 text-slate-400"
                          }`}
                        >
                          {c.money ? "деньги" : "бумага"}
                        </span>
                      )}
                    </span>
                    <span className="text-sm text-emerald-100/70">
                      {c.effective_pct !== c.configured_pct && (
                        <span className="mr-2 text-xs text-emerald-100/40 line-through">
                          {c.configured_pct}%
                        </span>
                      )}
                      <span className={c.effective_pct === 0 ? "text-slate-500" : "text-emerald-200"}>
                        {c.effective_pct}%
                      </span>
                      <span className="ml-2 text-emerald-100/50">
                        · {formatNumber(c.envelope_usdt)} USDT маржи
                      </span>
                      {/* Плечо у контуров разное: направленные под
                          FUTURES_LEVERAGE, сетка под GRID_LEVERAGE, а у funding
                          arb спотовая нога фондируется целиком. Общим
                          множителем его давать нельзя. */}
                      {c.notional_usdt != null && c.leverage > 1 && (
                        <span className="ml-1 text-sky-300/70" title={c.leverage_note}>
                          → {formatNumber(c.notional_usdt)} нотионала ({c.leverage}×)
                        </span>
                      )}
                    </span>
                  </div>

                  {/* Занятость есть у всех трёх контуров: used_usdt() считает
                      направленные (Signal), хеджи арбитража (×2 нотионала) и
                      маржу исполненных уровней сетки. null — посчитать нечем,
                      и это НЕ ноль: пустая полоса означала бы «свободно». */}
                  {usedPct != null ? (
                    <div className="mt-2">
                      <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
                        <div
                          className={`h-full rounded-full ${
                            c.over_envelope ? "bg-red-500" : "bg-emerald-500"
                          }`}
                          style={{ width: `${usedPct}%` }}
                        />
                      </div>
                      <div className="mt-1 text-[11px] text-emerald-100/50">
                        занято {formatNumber(c.used_usdt)} из {formatNumber(c.envelope_usdt)} USDT
                        {c.over_envelope && (
                          <span className="ml-1 text-red-300">— превышает конверт</span>
                        )}
                      </div>
                    </div>
                  ) : (
                    <div className="mt-1 text-[11px] text-emerald-100/30">
                      занятость посчитать нечем
                    </div>
                  )}

                  {c.note && (
                    <div className="mt-1 text-[11px] text-sky-300/70">{c.note}</div>
                  )}
                  {c.money_blocked && (
                    <div className="mt-1 text-[11px] text-red-300">{c.money_blocked}</div>
                  )}
                </div>
              );
            })}
          </div>

          <div className="mt-3 text-[11px] text-emerald-100/50">
            Нотионал ноги funding arb: {formatNumber(envelopes.arb_leg_notional_usdt)} USDT
            <span className="text-emerald-100/30">
              {" "}— выводится из конверта (конверт ÷ хеджи ÷ 2 ноги), отдельной настройки больше нет
            </span>
          </div>
        </section>
      )}

      {/* (#egress-monitor-2026-07-26) Доступность исходящей сети — замеры с
          самого инстанса. Контрольная группа (Cloudflare/Google/Telegram)
          отделяет «лежит биржа» от «лежит наш egress»: без неё инцидент 26.07
          выглядел как проблема HTX, и мы бы крутили HTX_API_HOSTNAME впустую. */}
      <section className="rounded-2xl border border-indigo-900/70 bg-indigo-950/10 p-5">
        <div className="mb-4 flex flex-col gap-2 md:flex-row md:items-center md:justify-between">
          <div>
            <h2 className="flex items-center gap-2 text-xl font-semibold text-indigo-200">
              <Wifi size={18} />
              Доступность исходящей сети
            </h2>
            <p className="text-sm text-indigo-100/60">
              Замеры с самого инстанса раз в минуту. Контрольная группа отделяет проблему биржи от
              проблемы egress — статус-страница платформы этот слой не покрывает.
            </p>
          </div>
          <label className="text-sm text-indigo-100/70">
            Окно
            <select
              value={egressHours}
              onChange={(e) => setEgressHours(e.target.value)}
              className="ml-2 rounded-xl border border-indigo-800 bg-black/40 px-3 py-2 text-indigo-100 outline-none focus:border-indigo-400"
            >
              <option value="6">6 часов</option>
              <option value="24">24 часа</option>
              <option value="72">3 дня</option>
              <option value="168">7 дней</option>
            </select>
          </label>
        </div>

        {egress?.status !== "ok" ? (
          <Empty text={egress?.note || "Монитор ещё не накопил данных"} />
        ) : (
          <div className="space-y-4">
            <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
              <MiniStat
                label="Доступность"
                value={`${egress.availability_pct}%`}
                tone={egress.availability_pct >= 99.5 ? "good" : egress.availability_pct >= 95 ? "warn" : "bad"}
              />
              <MiniStat
                label="Окон недоступности"
                value={(egress.outage_windows || []).length}
                tone={(egress.outage_windows || []).length === 0 ? "good" : "bad"}
              />
              <MiniStat label="Замеров" value={egress.samples} tone="good" />
              <MiniStat
                label="Худший DNS"
                value={egress.worst_dns_ms != null ? `${egress.worst_dns_ms} ms` : "—"}
                tone={(egress.worst_dns_ms ?? 0) > 2000 ? "bad" : (egress.worst_dns_ms ?? 0) > 500 ? "warn" : "good"}
              />
            </div>

            <div className="flex flex-wrap gap-2 text-xs">
              {Object.entries(egress.by_verdict || {}).map(([verdict, count]) => (
                <span
                  key={verdict}
                  className={`rounded-lg border px-2 py-1 ${
                    verdict === "ok"
                      ? "border-emerald-900/60 text-emerald-300"
                      : "border-red-900/60 text-red-300"
                  }`}
                >
                  {EGRESS_VERDICTS[verdict] || verdict}: {String(count)}
                </span>
              ))}
            </div>

            {(egress.outage_windows || []).length > 0 && (
              <div>
                <h3 className="mb-2 text-sm font-semibold uppercase tracking-wide text-indigo-100/50">
                  Окна недоступности — готовый список для тикета
                </h3>
                <div className="space-y-1">
                  {(egress.outage_windows || []).slice().reverse().slice(0, 12).map((w: any, idx: number) => (
                    <div key={idx} className="rounded-lg border border-red-900/50 bg-black/20 px-3 py-2 text-sm">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="font-semibold text-red-200">
                          {EGRESS_VERDICTS[w.verdict] || w.verdict}
                          {w.ongoing && <span className="ml-2 rounded bg-red-700 px-1.5 text-xs text-white">идёт сейчас</span>}
                        </span>
                        <span className="text-indigo-100/70">
                          {String(w.from).slice(11, 19)} → {String(w.to).slice(11, 19)} UTC · {w.minutes} мин
                        </span>
                      </div>
                      {(w.sample || []).length > 0 && (
                        <div className="mt-1 text-xs text-indigo-100/50">
                          {(w.sample || []).map((s: any) => `${s.h} (${s.s}/${s.e})`).join(" · ")}
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>
        )}
      </section>

      {/* (#exchange-diag-2026-07-26) Постадийный зонд DNS→TCP→TLS→HTTP. Каждая
          стадия отвечает на свой вопрос, и вердикт формулируется в терминах
          действия: переставить хост, поднять прокси или идти к платформе. */}
      <section className="rounded-2xl border border-violet-900/70 bg-violet-950/10 p-5">
        <div className="mb-4 flex flex-col gap-2 md:flex-row md:items-center md:justify-between">
          <div>
            <h2 className="text-xl font-semibold text-violet-200">Диагностика подключения к бирже</h2>
            <p className="text-sm text-violet-100/60">
              Постадийно: DNS → TCP → TLS → HTTP. Публичный эндпоинт, ключи не нужны — если он молчит,
              статус ключа значения не имеет. По кнопке: зонд занимает до 8 с на хост.
            </p>
          </div>
          <button
            onClick={runDiagnostics}
            disabled={diagLoading}
            className="flex items-center gap-2 rounded-xl bg-violet-700 px-4 py-2 font-semibold hover:bg-violet-600 disabled:opacity-50"
          >
            <Activity size={16} />
            {diagLoading ? "Проверяю..." : "Проверить сейчас"}
          </button>
        </div>

        {!diagnostics ? (
          <Empty text="Нажмите «Проверить сейчас»" />
        ) : (
          <div className="space-y-6">
            {/* (#okx-satellite-2026-09-02) Обе биржи независимо от того, какая
                сейчас торгует — карточка активной подсвечена, видимость обеих
                нужна заранее, до переключения ACTIVE_EXCHANGE. */}
            <ExchangeDiagnosticsCard
              label="HTX"
              data={diagnostics.htx}
              active={diagnostics.active_exchange === "htx"}
            />
            <ExchangeDiagnosticsCard
              label="OKX"
              data={diagnostics.okx}
              active={diagnostics.active_exchange === "okx"}
            />
          </div>
        )}
      </section>

      <section className="rounded-2xl border border-emerald-900 bg-black/30 p-5">
        <h2 className="mb-4 flex items-center gap-2 text-xl font-semibold text-emerald-200">
          <Activity size={18} />
          Production blockers
        </h2>
        {blockers.length > 0 ? (
          <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
            {blockers.map((blocker: string, idx: number) => (
              <div key={idx} className="rounded-xl border border-red-900/70 bg-red-950/30 p-3 text-sm text-red-100">
                {blocker}
              </div>
            ))}
          </div>
        ) : (
          <Empty text="Жёстких блокеров нет" />
        )}

        {warnings.length > 0 && (
          <div className="mt-4">
            <h3 className="mb-2 text-sm font-semibold uppercase tracking-wide text-yellow-200/70">
              Предупреждения · {warnings.length}
            </h3>
            {/* Мягкие: в бумажном режиме не держат go-live, но в live бэкенд
                переливает их в жёсткие. То есть это ровно тот список, который
                придётся закрыть перед боем. */}
            <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
              {warnings.map((warning: string, idx: number) => (
                <div key={idx} className="rounded-xl border border-yellow-900/60 bg-yellow-950/20 p-3 text-sm text-yellow-100">
                  {warning}
                </div>
              ))}
            </div>
          </div>
        )}
      </section>
    </AppShell>
  );
}

// Вердикты монитора на человеческом языке: разница между ними — это разница
// между «писать бирже», «менять хост» и «идти к платформе».
const EGRESS_VERDICTS: Record<string, string> = {
  ok: "норма",
  partial: "часть бирж недоступна",
  exchanges_unreachable: "биржи недоступны, контрольные живы",
  egress_down: "не работает исходящая сеть инстанса",
};

function MiniStat({ label, value, tone }: { label: string; value: any; tone: "good" | "warn" | "bad" }) {
  const cls = tone === "good" ? "text-emerald-300" : tone === "warn" ? "text-yellow-300" : "text-red-300";
  return (
    <div className="rounded-xl border border-indigo-900/60 bg-black/20 p-3">
      <div className="text-xs text-indigo-100/50">{label}</div>
      <div className={`mt-1 text-xl font-bold ${cls}`}>{value}</div>
    </div>
  );
}

function DiagHost({ host }: { host: any }) {
  const stages: [string, any][] = [
    ["DNS", host.dns],
    ["TCP", host.tcp],
    ["TLS", host.tls],
    ["HTTP", host.http],
  ];
  return (
    <div className="rounded-xl border border-violet-900/50 bg-black/20 p-3">
      <div className="font-semibold text-violet-100">{host.host}</div>
      <div className="mt-2 flex flex-wrap gap-1.5 text-xs">
        {stages.map(([name, stage]) => {
          if (!stage) return <span key={name} className="rounded border border-violet-950 px-2 py-0.5 text-violet-100/30">{name} —</span>;
          const ok = stage.ok;
          return (
            <span
              key={name}
              title={stage.error || stage.body || ""}
              className={`rounded border px-2 py-0.5 ${ok ? "border-emerald-900/60 text-emerald-300" : "border-red-900/60 text-red-300"}`}
            >
              {name} {ok ? (stage.ms != null ? `${stage.ms}ms` : "ok") : stage.status || stage.error_type || "fail"}
            </span>
          );
        })}
      </div>
      {host.verdict && <div className="mt-2 text-xs text-violet-100/60">{host.verdict}</div>}
    </div>
  );
}

// (#okx-satellite-2026-09-02) Один зонд-объект (та же форма, что раньше
// отдавал единственный /system/exchange-diagnostics) — рендерится дважды,
// для HTX и для OKX, каждая из /system/exchange-diagnostics-all.
function ExchangeDiagnosticsCard({ label, data, active }: { label: string; data: any; active: boolean }) {
  if (!data) {
    return (
      <div className="rounded-xl border border-violet-900/40 bg-black/20 p-4">
        <div className="mb-2 text-sm font-semibold text-violet-100/50">{label}</div>
        <Empty text="Нет данных" />
      </div>
    );
  }

  return (
    <div>
      <div className="mb-2 flex items-center gap-2">
        <h3 className="text-sm font-semibold uppercase tracking-wide text-violet-100/70">{label}</h3>
        {active && (
          <span className="rounded-lg bg-emerald-700 px-2 py-0.5 text-xs font-semibold text-white">
            активна
          </span>
        )}
      </div>

      <div className="rounded-xl border border-violet-900/60 bg-black/30 p-4">
        <div className="text-sm text-violet-100/60">Вердикт</div>
        <div className={`mt-1 font-semibold ${data.any_host_reachable ? "text-emerald-300" : "text-red-300"}`}>
          {data.verdict}
        </div>
        <div className="mt-3 grid grid-cols-1 gap-x-6 md:grid-cols-2">
          <InfoRow label="Рекомендуемый хост" value={data.recommended_hostname || "—"} danger={!data.recommended_hostname} />
          <InfoRow label="Прокси настроен" value={data.proxy_configured ? "да" : "нет"} />
          <InfoRow
            label="Размыкатель"
            value={
              data.circuit?.open
                ? `разомкнут, ещё ${data.circuit.opens_in_sec}с`
                : `замкнут (подряд ошибок: ${data.circuit?.consecutive_failures ?? 0})`
            }
            danger={Boolean(data.circuit?.open)}
          />
          <InfoRow label="Активный хост" value={data.circuit?.active_host || "—"} />
          <InfoRow label="Проверено" value={String(data.checked_at || "").replace("T", " ")} />
        </div>
      </div>

      <div className="mt-3 grid grid-cols-1 gap-3 lg:grid-cols-2">
        <div>
          <h4 className="mb-2 text-xs font-semibold uppercase tracking-wide text-violet-100/50">Хосты биржи</h4>
          <div className="space-y-2">
            {(data.hosts || []).map((h: any) => <DiagHost key={h.host} host={h} />)}
          </div>
        </div>
        <div>
          <h4 className="mb-2 text-xs font-semibold uppercase tracking-wide text-violet-100/50">
            Контрольные хосты — живы ли они, решает, где искать
          </h4>
          <p className="mb-2 text-xs text-violet-100/40">
            Здесь любой HTTP-ответ — успех. 302 или 404 значат, что сеть дошла.
          </p>
          <div className="space-y-2">
            {(data.control_hosts || []).map((h: any) => <DiagHost key={h.host} host={h} />)}
          </div>
        </div>
      </div>

      <p className="mt-2 text-xs text-violet-100/50">{data.note}</p>
    </div>
  );
}

function HealthCard({ icon, title, value, subtitle, status }: { icon: any; title: string; value: any; subtitle: string; status: "good" | "warn" | "bad" }) {
  const tone = status === "good" ? "text-emerald-300" : status === "warn" ? "text-yellow-300" : "text-red-300";
  return (
    <div className="rounded-2xl border border-emerald-900 bg-black/30 p-5">
      <div className="mb-3 flex items-center justify-between text-emerald-100/60">
        <span className="text-sm">{title}</span>
        {icon}
      </div>
      <div className={`text-2xl font-bold ${tone}`}>{value}</div>
      <div className="mt-1 text-xs text-emerald-100/50">{subtitle}</div>
    </div>
  );
}

function Panel({ title, children }: { title: string; children: any }) {
  return (
    <div className="rounded-2xl border border-emerald-900 bg-black/30 p-5">
      <h2 className="mb-4 text-xl font-semibold text-emerald-200">{title}</h2>
      <div className="space-y-2">{children}</div>
    </div>
  );
}

function LoopRow({ title, enabled, created, done }: { title: string; enabled: any; created: any; done: any }) {
  // `task_done = true` для фонового цикла означает, что он ЗАВЕРШИЛСЯ, то есть
  // упал или вышел — здоровое состояние это false. Показывать сырой булев
  // «Task done: false» пятью строками подряд значит пугать нормой: экран
  // выглядит как пять провалов, хотя всё работает.
  const alive = Boolean(created) && !Boolean(done);
  return (
    <div className="rounded-xl border border-emerald-950 bg-black/20 p-3">
      <InfoRow label={title} value={enabled ? "enabled" : "disabled"} danger={!enabled} />
      <InfoRow
        label="Состояние"
        value={!created ? "не запущен" : done ? "ОСТАНОВЛЕН" : "работает"}
        danger={Boolean(enabled) && !alive}
      />
    </div>
  );
}

function InfoRow({ label, value, danger }: { label: string; value: any; danger?: boolean }) {
  return (
    <div className="flex items-start justify-between gap-3 border-b border-emerald-950 py-2 text-sm last:border-b-0">
      <span className="text-emerald-100/50">{label}</span>
      <span className={danger ? "text-right font-semibold text-red-300" : "text-right font-semibold text-emerald-100"}>{value}</span>
    </div>
  );
}

function Empty({ text }: { text: string }) {
  return <div className="rounded-xl border border-emerald-950 bg-black/20 p-6 text-center text-emerald-100/50">{text}</div>;
}

// (#live-preflight-2026-09-16) Статусы из services/live_preflight.py.
const PREFLIGHT_MARK: Record<string, string> = { ok: "✓", info: "·", warn: "!", fail: "✗" };

// (#exchange-reconciliation-2026-09-16) Типы из services/exchange_reconciliation.py.
const RECONCILIATION_LABELS: Record<string, string> = {
  exchange_below_book: "На бирже меньше учёта",
  exchange_above_book: "На бирже больше учёта",
  stale_robot_order: "Зависший ордер робота",
  orphan_robot_stop: "Стоп робота без сделки",
  stray_robot_stop: "Лишний стоп робота",
  exchange_stop_missing: "Нет стопа на бирже",
  untracked_position_in_robot_margin_mode: "Позиция в режиме маржи робота",
  stop_fetch_failed: "Стопы не прочитаны",
};

function reconciliationLabel(type: any) {
  return RECONCILIATION_LABELS[String(type)] || String(type || "-");
}

function reconciliationValue(item: any) {
  const where = [item?.symbol, item?.side, item?.margin_mode].filter(Boolean).join(" ");
  if (item?.book_qty != null || item?.exchange_qty != null) {
    return `${where} · учёт ${item?.book_qty ?? "-"} / биржа ${item?.exchange_qty ?? "-"}`;
  }
  if (item?.order_id) return `${where} · ордер ${item.order_id}`;
  return where || "-";
}

function formatNumber(value: any) {
  const num = Number(value);
  if (!Number.isFinite(num)) return "-";
  return num.toFixed(4);
}

function formatDate(value: any) {
  if (!value) return "-";
  const date = new Date(String(value));
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toISOString().replace("T", " ").replace(".000Z", "Z");
}

function shortPath(value: any) {
  if (!value) return "-";
  const text = String(value);
  return text.length > 36 ? `...${text.slice(-33)}` : text;
}
