"use client";

import { useEffect, useState } from "react";
import AppShell from "../../components/AppShell";
import { apiGet } from "../../lib/api";
import { Activity, AlertTriangle, BarChart3, RefreshCw, ShieldCheck } from "lucide-react";

export default function AnalyticsPage() {
  const [summary, setSummary] = useState<any>(null);
  const [quality, setQuality] = useState<any>(null);
  const [readiness, setReadiness] = useState<any>(null);
  const [rootCause, setRootCause] = useState<any>(null);
  const [symbolPerf, setSymbolPerf] = useState<any>(null);
  const [validationGates, setValidationGates] = useState<any>(null);
  const [mfeMae, setMfeMae] = useState<any>(null);
  const [depthCoverage, setDepthCoverage] = useState<any>(null);
  const [expectancy, setExpectancy] = useState<any>(null);
  const [reasons, setReasons] = useState<any>(null);
  const [entryDrift, setEntryDrift] = useState<any>(null);
  const [mfeWindow, setMfeWindow] = useState<string>("168");
  const [loading, setLoading] = useState(false);

  async function loadAll() {
    setLoading(true);
    try {
      const mfeQs = mfeWindow === "all" ? "" : `&window_hours=${mfeWindow}`;
      const [summaryData, qualityData, readinessData, rootCauseData, symbolPerfData, validationData, mfeMaeData, depthData, expectancyData, reasonsData, entryDriftData] = await Promise.all([
        apiGet("/analytics/summary"),
        apiGet("/analytics/signal-quality"),
        apiGet("/system/readiness"),
        apiGet("/analytics/outcome-root-cause?reason=failed_setup_exit&limit=500"),
        apiGet("/analytics/symbol-performance?lookback=12"),
        apiGet("/analytics/validation-gates"),
        apiGet(`/analytics/mfe-mae?limit=500${mfeQs}`).catch(() => null),
        // (#depth-failopen-2026-07-27) Эндпоинт был, витрины не было.
        apiGet("/analytics/depth-coverage?limit=200").catch(() => null),
        apiGet("/analytics/expectancy").catch(() => null),
        apiGet("/analytics/reason-breakdown?limit=500").catch(() => null),
        // (#entry-drift-2026-09-19) Окно то же, что у MFE: обе метрики про одну
        // выборку, и разные окна рядом читались бы как противоречие.
        apiGet(`/analytics/entry-drift?limit=500${mfeQs}`).catch(() => null),
      ]);
      setSummary(summaryData);
      setQuality(qualityData);
      setReadiness(readinessData);
      setRootCause(rootCauseData);
      setSymbolPerf(symbolPerfData);
      setValidationGates(validationData);
      setMfeMae(mfeMaeData);
      setDepthCoverage(depthData);
      setExpectancy(expectancyData);
      setReasons(reasonsData);
      setEntryDrift(entryDriftData);
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    loadAll();
  }, [mfeWindow]);


  // (#ui-cleanup-2026-07-28) Валовый результат = net + издержки. Разделение
  // важнее любой из двух цифр по отдельности: оно отвечает, проблема в
  // направлении или в стоимости оборота.
  const closedCount = summary?.closed_signals ?? 0;
  const grossPnl =
    summary?.total_net_pnl_honest_usdt != null && summary?.total_costs_usdt != null
      ? Number(summary.total_net_pnl_honest_usdt) + Number(summary.total_costs_usdt)
      : null;
  const grossPerTrade = grossPnl != null && closedCount ? grossPnl / closedCount : null;
  const costPerTrade =
    summary?.total_costs_usdt != null && closedCount
      ? Number(summary.total_costs_usdt) / closedCount
      : null;

  return (
    <AppShell>
        <header className="flex flex-col gap-4 md:flex-row md:items-center md:justify-between">
          <div>
            <h1 className="flex items-center gap-3 text-3xl font-bold text-emerald-300">
              <BarChart3 />
              Profit & Readiness Analytics
            </h1>
            {/* (#analytics-audit-2026-09-05) Подзаголовок обещал Telegram
                delivery — панель, убранную отсюда 28.07 как дубль с /health.
                Страница полтора месяца описывала себя разделом, которого в ней
                нет. Описание, живущее отдельно от содержимого, устаревает молча. */}
            <p className="mt-2 text-emerald-100/60">
              Деньги и качество сигналов: ожидание на сделку, куда уходит результат,
              экономика оборота и гейты прибыльности.
            </p>
          </div>

          <button
            onClick={loadAll}
            className="flex items-center gap-2 rounded-xl bg-emerald-800 px-4 py-2 font-semibold hover:bg-emerald-700"
          >
            <RefreshCw size={16} />
            {loading ? "Обновление..." : "Обновить"}
          </button>
        </header>

        {/* (#analytics-window-2026-07-10) Явные окна выборки: Net PnL/Winrate —
            ВСЯ история (единый источник истины), quality-метрики — последние 200
            закрытых. Failed setup красный только если причина ЖИВАЯ (7д). */}
        <section className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-5">
          {/* (#phantom-fill-2026-07-25) Показываем ЧЕСТНЫЙ PnL. Сырой
              total_net_pnl_usdt завышен фантомными филлами (защитные ветки
              книжили цену выхода по экономическому гейту, а не по рынку) —
              главная карточка дашборда показывала прибыль, которой не было. */}
          <StatCard
            title="Net PnL (вся история, честный)"
            value={`${summary?.total_net_pnl_honest_usdt ?? summary?.total_net_pnl_usdt ?? 0} USDT`}
            danger={(summary?.total_net_pnl_honest_usdt ?? summary?.total_net_pnl_usdt ?? 0) < 0}
            good={(summary?.total_net_pnl_honest_usdt ?? summary?.total_net_pnl_usdt ?? 0) > 0}
            note={
              (summary?.phantom_fill_count ?? 0) > 0
                ? `в сыром PnL завышение +${summary.phantom_fill_overstatement_usdt} USDT на ${summary.phantom_fill_count} фантомн. филлах`
                : undefined
            }
          />
          {/* (#analytics-honest-winrate-2026-07-27) Winrate тоже по честному PnL:
              сырой засчитывал фантомный филл в победы, и карточка противоречила
              карточке PnL слева. */}
          <StatCard
            title="Winrate (вся история, честный)"
            value={`${summary?.winrate_honest ?? summary?.winrate ?? 0}%`}
            warn={(summary?.winrate_honest ?? summary?.winrate ?? 0) < 45}
            good={(summary?.winrate_honest ?? summary?.winrate ?? 0) >= 50}
            note={
              summary?.winrate_honest != null && summary?.winrate != null && summary.winrate_honest !== summary.winrate
                ? `сырой показывал ${summary.winrate}%`
                : undefined
            }
          />
          <StatCard title={`Failed setup (посл. ${quality?.total_closed ?? "?"})`} value={quality?.by_reason?.failed_setup_exit ?? 0} danger={(quality?.by_reason?.failed_setup_exit ?? 0) > 0 && rootCause?.is_active !== false} good={(quality?.by_reason?.failed_setup_exit ?? 0) > 0 && rootCause?.is_active === false} />
          <StatCard title={`Positive→Negative (посл. ${quality?.total_closed ?? "?"})`} value={`${quality?.positive_then_negative_rate ?? 0}%`} warn={(quality?.positive_then_negative_rate ?? 0) > 25} />
          {/* (#analytics-capture-2026-07-27) Здесь стоял `mfe_capture_rate` из
              /signal-quality — это ДОЛЯ ЗАКРЫТИЙ по причине adaptive_mfe_capture,
              а не доля забранного пика. Оператор читал «мы забираем N% хода», а
              видел «N% выходов прошли через одну конкретную ветку». Зелёный цвет
              при count > 0 добивал: любая одна сделка красила карточку в успех.
              Теперь — настоящий capture: sum(result)/sum(MFE) по окну. */}
          <StatCard
            title={`Capture MFE (${mfeWindowLabel(mfeWindow)})`}
            value={mfeMae?.overall?.capture_rate_pct != null ? `${mfeMae.overall.capture_rate_pct}%` : "—"}
            good={(mfeMae?.overall?.capture_rate_pct ?? 0) >= 50}
            warn={mfeMae?.overall?.capture_rate_pct != null && mfeMae.overall.capture_rate_pct < 50 && mfeMae.overall.capture_rate_pct >= 25}
            danger={mfeMae?.overall?.capture_rate_pct != null && mfeMae.overall.capture_rate_pct < 25}
            note={
              mfeMae?.overall?.capture_rate_pct != null
                ? `медиана ${mfeMae.overall.capture_rate_median_pct ?? "—"}% · n=${mfeMae.overall.capture_sample_count ?? 0} · выходов через adaptive_mfe_capture: ${quality?.mfe_capture_count ?? 0}`
                : undefined
            }
          />
        </section>

        {/* (#analytics-audit-2026-09-05) Панель Production readiness убрана:
            она была второй копией одного и того же. `/health` показывает тот же
            `/system/readiness` вместе с сетевой диагностикой, состоянием бирж и
            полным списком блокеров — то есть с контекстом, без которого блокер
            всё равно не разобрать. Здесь оставался огрызок: READY/BLOCKED и
            голый перечень.

            Тот же довод, по которому 28.07 отсюда убрали Telegram delivery:
            техническое состояние живёт на /health, деньги — здесь. Одна
            поверхность правды вместо двух, расходящихся молча. */}
        <section className="grid grid-cols-1 gap-4 lg:grid-cols-2">

          {/* (#ui-cleanup-2026-07-28) Здесь была панель Telegram delivery 24h:
              пять строк, из которых SLA держится на 100% всё время наблюдений.
              Метрика, которая не меняется, ничего не сообщает — а место на
              странице занимает. Доставка живёт на /health, где ей и положено
              быть рядом с остальным техническим состоянием.

              На её месте — экономика оборота. Именно она оказалась главной:
              валовый результат +40.56, комиссии −142.20, net −101.64. */}
          <Panel title="Экономика оборота" icon={<Activity size={18} />}>
            <Metric
              label="Валовый результат"
              value={`${grossPnl != null ? grossPnl.toFixed(2) : "—"} USDT`}
              good={(grossPnl ?? 0) > 0}
            />
            <Metric
              label="Комиссии"
              value={`−${(summary?.total_costs_usdt ?? 0).toFixed(2)} USDT`}
              warn
            />
            <Metric
              label="Net (честный)"
              value={`${(summary?.total_net_pnl_honest_usdt ?? 0).toFixed(2)} USDT`}
              warn={(summary?.total_net_pnl_honest_usdt ?? 0) < 0}
            />
            <Metric
              label="Валовое на сделку"
              value={grossPerTrade != null ? `${grossPerTrade.toFixed(3)} USDT` : "—"}
              good={(grossPerTrade ?? 0) > 0}
            />
            <Metric
              label="Издержки на сделку"
              value={costPerTrade != null ? `${costPerTrade.toFixed(3)} USDT` : "—"}
              warn
            />
            {grossPerTrade != null && costPerTrade != null && grossPerTrade > 0 && (
              <p className="mt-3 text-xs text-yellow-200/80">
                Направление угадывается в плюс, но оборот стоит в{" "}
                {(costPerTrade / grossPerTrade).toFixed(1)}× дороже, чем приносит.
              </p>
            )}
          </Panel>

          <Panel title="Гейты прибыли" icon={<AlertTriangle size={18} />}>
            <Metric label="Закрытых для валидации" value={`${validationGates?.closed_count ?? 0} / ${validationGates?.min_closed ?? readiness?.required_gates?.closed_validation_signals ?? 200}`} warn={!validationGates?.gates?.min_closed_outcomes} />
            {/* (#analytics-window-2026-07-10) Без фолбэка на total: rolling-окно
                (последние 50) и вся история — разные числа, подмена вводила бы
                в заблуждение при недоступном validation-эндпоинте. */}
            {/* (#phantom-fill-2026-07-25) Гейт судит по ЧЕСТНОМУ PnL — показываем
                ровно ту цифру, по которой принимается решение о live. */}
            <Metric label="Rolling net PnL (честный)" value={validationGates?.net_pnl_honest_usdt != null ? `${validationGates.net_pnl_honest_usdt} USDT` : validationGates?.net_pnl_usdt != null ? `${validationGates.net_pnl_usdt} USDT` : "—"} good={validationGates?.gates?.rolling_net_pnl_positive} warn={validationGates != null && !validationGates?.gates?.rolling_net_pnl_positive} />
            <Metric
              label="Фантомные филлы в окне"
              value={
                validationGates == null
                  ? "—"
                  : (validationGates.phantom_fill_count ?? 0) === 0
                    ? "нет"
                    : `${validationGates.phantom_fill_count} шт · +${validationGates.phantom_fill_overstatement_usdt} USDT завышения`
              }
              good={validationGates?.gates?.no_phantom_fills_in_sample}
              warn={validationGates != null && !validationGates?.gates?.no_phantom_fills_in_sample}
            />
            <Metric label="Провал сетапа" value={`${validationGates?.failed_setup_share_pct ?? 0}% / max ${validationGates?.failed_setup_max_pct ?? 35}%`} warn={!validationGates?.gates?.failed_setup_below_threshold} />
            <Metric label="Positive→Negative" value={`${validationGates?.positive_then_negative_rate_pct ?? 0}% / max ${validationGates?.positive_then_negative_max_pct ?? 25}%`} warn={!validationGates?.gates?.positive_then_negative_below_threshold} />
            <Metric label="Захват MFE включён" value={readiness?.required_gates?.adaptive_mfe_capture_enabled ? "yes" : "no"} />
            {/* (#analytics-audit-2026-09-05) Строка «Telegram SLA min» убрана.
                Она показывала ТРЕБОВАНИЕ (99%) и ни разу — фактическую доставку:
                по ней нельзя было понять, пройден гейт или нет. Все остальные
                строки этой панели устроены как «факт / порог», и одна, где факта
                нет, читается как выполненная. Сама доставка живёт на /health. */}
          </Panel>
        </section>

        {/* (#entry-drift-2026-09-19) Сигнал ждёт, пока цена сама придёт в
            коридор зоны, и открывается по ней же — одинаково в бумаге и в live.
            Цена входит в коридор с одной стороны, поэтому факт входа
            оказывается у дальней от цели границы. Это и есть выигрыш, который
            забрал бы лимитный ордер по цене цели; рядом — мейкерская ставка,
            вторая половина того же перехода. */}
        {entryDrift?.status === "ok" && (
          <section className="rounded-2xl border border-amber-900/70 bg-amber-950/10 p-5">
            <h2 className="mb-1 text-xl font-semibold text-amber-200">
              Цена входа: цель против факта
            </h2>
            <p className="mb-4 text-sm text-emerald-100/50">
              Что дал бы переход на лимитный ордер. Выборка: {entryDrift.sample_count ?? "—"} закрытых
              {entryDrift.window_hours ? ` за ${entryDrift.window_hours} ч` : " за всю историю"}.
            </p>
            <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
              <div>
                <Metric
                  label="Вход против цели зоны"
                  value={`${(entryDrift.overall?.entry_vs_target_pct ?? 0).toFixed(3)}% от номинала`}
                  warn={(entryDrift.overall?.entry_vs_target_pct ?? 0) < 0}
                />
                <Metric
                  label="Вход против рынка на планировании"
                  value={`${(entryDrift.overall?.entry_vs_mid_pct ?? 0).toFixed(3)}% — это ожидание коридора уже даёт`}
                  good={(entryDrift.overall?.entry_vs_mid_pct ?? 0) > 0}
                />
                <Metric
                  label="Входов с перенесённой целью"
                  value={`${(entryDrift.overall?.limit_share_pct ?? 0).toFixed(1)}% (${entryDrift.overall?.limit_trades ?? 0} из ${entryDrift.sample_count ?? 0})`}
                />
              </div>
              <div>
                <Metric
                  label="Выигрыш лимита по цене"
                  value={`${(entryDrift.overall?.limit_gain_usdt ?? 0).toFixed(2)} USDT`}
                  good={(entryDrift.overall?.limit_gain_usdt ?? 0) > 0}
                />
                <Metric
                  label="На сделку"
                  value={`${(entryDrift.overall?.limit_gain_per_trade_usdt ?? 0).toFixed(3)} USDT`}
                />
                <Metric
                  label="Плюс мейкерская ставка"
                  value={
                    entryDrift.overall?.maker_saving_pct != null
                      ? `−${entryDrift.overall.maker_saving_pct.toFixed(3)}% от номинала на входе`
                      : "—"
                  }
                  good
                />
                <Metric
                  label="Стоимость оборота"
                  value={
                    entryDrift.overall?.avg_round_trip_pct != null
                      ? `${entryDrift.overall.avg_round_trip_pct.toFixed(3)}% от номинала`
                      : "—"
                  }
                />
                {/* Чем лимит платит за лучшую цену: цена должна дойти до самой
                    цели, иначе сделки нет вовсе. Без этой доли выигрыш на цене
                    не с чем сопоставить. */}
                <Metric
                  label="Дошло до сделки"
                  value={
                    entryDrift.fill_rate?.fill_rate_pct != null
                      ? `${entryDrift.fill_rate.fill_rate_pct.toFixed(1)}% (${entryDrift.fill_rate.reached_entry} из ${entryDrift.fill_rate.signals})`
                      : "—"
                  }
                />
                <Metric
                  label="Лимит не исполнился"
                  value={`${entryDrift.fill_rate?.limit_not_filled ?? 0} · вход: ${entryDrift.entry_order_type ?? "—"}`}
                  warn={(entryDrift.fill_rate?.limit_not_filled ?? 0) > 0}
                />
              </div>
            </div>
            <div className="mt-4 flex flex-wrap gap-2">
              {Object.entries(entryDrift.by_mode || {}).map(([mode, item]: [string, any]) => (
                <span
                  key={mode}
                  className="rounded-lg border border-emerald-950/60 bg-black/20 px-3 py-1.5 text-xs text-emerald-100/70"
                >
                  <span className="font-semibold text-emerald-200">{mode}</span> ×{item.trades}
                  {item.entry_vs_target_pct != null ? ` · к цели ${item.entry_vs_target_pct.toFixed(3)}%` : ""}
                  {item.limit_gain_usdt ? ` · ${item.limit_gain_usdt.toFixed(2)} USDT` : ""}
                </span>
              ))}
            </div>
            <p className="mt-3 text-xs text-yellow-200/80">{entryDrift.note}</p>

            {/* (#entry-mode-quality-2026-09-19) Сам разрыв по деньгам ещё не
                отвечает, хуже ли рыночный вход ПО СУЩЕСТВУ. Отвечает edge_ratio —
                отношение хода в нашу сторону к ходу против, оно от цены
                исполнения не зависит. Рядом результат, нормированный на номинал:
                рыночные сделки крупнее. */}
            {(mfeMae?.by_entry_mode || []).length > 0 && (
              <div className="mt-5 border-t border-emerald-950 pt-4">
                <h3 className="mb-1 text-sm font-semibold text-emerald-200">
                  Хуже ли рыночный вход по существу
                </h3>
                <p className="mb-3 text-xs text-emerald-100/50">
                  edge_ratio — ход в нашу сторону против хода против нас, от цены входа не зависит.
                </p>
                <div className="space-y-1">
                  {(mfeMae.by_entry_mode || []).map((m: any) => (
                    <div
                      key={m.entry_mode}
                      className="grid grid-cols-2 items-center gap-2 rounded-lg border border-emerald-950/60 bg-black/20 px-3 py-2 text-xs md:grid-cols-[150px_repeat(5,1fr)]"
                    >
                      <span className="font-semibold text-emerald-100">
                        {m.entry_mode} <span className="font-normal text-emerald-100/40">×{m.count}</span>
                      </span>
                      <span className="text-emerald-100/70">
                        MFE {Number(m.avg_mfe_pct ?? 0).toFixed(2)}%
                      </span>
                      <span className="text-emerald-100/70">
                        MAE {Number(m.avg_mae_pct ?? 0).toFixed(2)}%
                      </span>
                      <span className={Number(m.edge_ratio ?? 0) >= 1 ? "font-semibold text-emerald-300" : "font-semibold text-red-300"}>
                        edge {m.edge_ratio ?? "—"}
                      </span>
                      <span className={Number(m.net_pnl_usdt ?? 0) >= 0 ? "text-emerald-300" : "text-red-300"}>
                        {Number(m.net_pnl_usdt ?? 0).toFixed(2)} USDT
                      </span>
                      <span className={Number(m.net_pnl_per_notional_pct ?? 0) >= 0 ? "text-emerald-300" : "text-red-300"}>
                        {m.net_pnl_per_notional_pct != null ? `${m.net_pnl_per_notional_pct.toFixed(3)}% номинала` : "—"}
                      </span>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </section>
        )}

        {/* (#ui-cleanup-2026-07-28) Здесь был «Reason breakdown» — плитки со
            СЧЁТЧИКАМИ закрытий по причинам. Число закрытий ни на что не отвечает:
            stop_loss 91 раз и tp2_reached 20 раз выглядят как «стопов больше»,
            хотя первое это −206.73, а второе +66.39. Считать надо деньги.

            На их месте — причины закрытий по вкладу в результат: сразу видно,
            какая ветка кормит, а какая ест. Именно так и нашлось, что
            breakeven_lock даёт 45 сделок при 2 победах. */}
        <section className="rounded-2xl border border-emerald-900 bg-black/30 p-5">
          <h2 className="mb-1 text-xl font-semibold text-emerald-200">Куда уходят деньги</h2>
          <p className="mb-4 text-sm text-emerald-100/50">
            Причины закрытий по вкладу в net PnL. Выборка: последние{" "}
            {reasons?.sample_closed_signals ?? "—"} закрытых.
          </p>
          <div className="space-y-1">
            {(reasons?.items || []).map((r: any) => (
              <ReasonRow key={r.reason} item={r} scale={reasonScale(reasons)} />
            ))}
          </div>
        </section>

        {/* (#expectancy-2026-07-27) Ожидание на сделку — критерий, по которому
            теперь понижаются символы. Win-rate рядом справочно: 67% побед при
            payoff 0.11 это убыточная система, и гвард по win-rate такое
            пропускал. */}
        {expectancy?.status === "ok" && (
          <section className="rounded-2xl border border-violet-900/70 bg-violet-950/10 p-5">
            <div className="mb-4">
              <h2 className="text-xl font-semibold text-violet-200">Ожидание на сделку</h2>
              <p className="text-sm text-violet-100/60">
                Сколько приносит одна средняя сделка после комиссий и проскальзывания.
                Единственное число, по которому осмысленно сравнивать символы и сетапы.
              </p>
            </div>

            {/* (#analytics-audit-2026-09-05) Выборка идёт ПЕРВОЙ. Эндпоинт
                возвращает `sample`, а страница показывала payoff и winrate без
                неё — ровно ту ловушку, о которой предупреждает примечание того
                же ответа: 67% побед при payoff 0.11 это убыточная система.
                Соседняя страница бэктеста ставит размер выборки первым
                намеренно; здесь его не было вовсе. */}
            <div className="mb-4 grid grid-cols-2 gap-3 md:grid-cols-5">
              <MiniStat
                label="Сделок в выборке"
                value={expectancy.sample ?? "—"}
                tone={
                  (expectancy.sample ?? 0) >= 100
                    ? "good"
                    : (expectancy.sample ?? 0) >= 30
                      ? "warn"
                      : "bad"
                }
              />
              <MiniStat
                label="Ожидание"
                value={`${expectancy.overall?.expectancy_usdt ?? 0} USDT`}
                tone={(expectancy.overall?.expectancy_usdt ?? 0) > 0 ? "good" : "bad"}
              />
              <MiniStat
                label="Выплата"
                value={expectancy.overall?.payoff_ratio ?? "—"}
                tone={(expectancy.overall?.payoff_ratio ?? 0) >= 1 ? "good" : "bad"}
              />
              <MiniStat
                label="Винрейт"
                value={`${expectancy.overall?.winrate_pct ?? 0}%`}
                tone="neutral"
              />
              <MiniStat
                label="Издержки к ходу"
                value={`${expectancy.overall?.cost_share_of_gross_pct ?? "—"}%`}
                tone={(expectancy.overall?.cost_share_of_gross_pct ?? 0) > 100 ? "bad" : "warn"}
              />
            </div>

            <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
              <ExpectancyList title="По символам" items={expectancy.by_symbol} keyName="symbol" />
              <ExpectancyList
                title="По причинам входа"
                items={expectancy.by_entry_reason}
                keyName="entry_reason"
              />
            </div>

            {/* Примечание приходит с бэкенда и живёт в одном месте: пересказ во
                фронте — это вторая копия, расходящаяся молча (ровно так
                разъехалась методика на странице бэктеста). */}
            {expectancy.note && (
              <p className="mt-4 text-xs text-violet-100/45">{expectancy.note}</p>
            )}
          </section>
        )}

        <section className="rounded-2xl border border-yellow-900/70 bg-yellow-950/10 p-5">
          <div className="mb-4 flex flex-col gap-2 md:flex-row md:items-center md:justify-between">
            <div>
              <h2 className="text-xl font-semibold text-yellow-200">Защита по прибыльности символов</h2>
              <p className="text-sm text-yellow-100/60">
                История по символам за {symbolPerf?.window_hours ? `${Math.round(symbolPerf.window_hours / 24)} дн.` : "30 дн."} (витрина).
                «no_history» = нет закрытий в окне; живой guard судит по 24ч. Решения публикации тут НЕ меняются.
              </p>
            </div>
            <div className="grid grid-cols-3 gap-2 text-center text-sm">
              <div className="rounded-lg border border-red-900/50 px-3 py-2 text-red-200">Blocked<br />{symbolPerf?.blocked_count ?? 0}</div>
              <div className="rounded-lg border border-yellow-900/50 px-3 py-2 text-yellow-200">Reduced<br />{symbolPerf?.reduced_count ?? 0}</div>
              <div className="rounded-lg border border-emerald-900/50 px-3 py-2 text-emerald-200">OK<br />{symbolPerf?.ok_count ?? 0}</div>
            </div>
          </div>

          <div className="grid grid-cols-1 gap-3 lg:grid-cols-3">
            {(symbolPerf?.items || []).slice(0, 9).map((item: any) => (
              <div key={item.symbol} className="rounded-xl border border-yellow-900/50 bg-black/20 p-4">
                <div className="flex items-center justify-between gap-2">
                  <h3 className="font-semibold text-yellow-100">{item.symbol}</h3>
                  <span className={item.classification === "blocked" ? "text-red-300" : item.classification === "reduced" ? "text-yellow-300" : "text-emerald-300"}>
                    {item.classification}
                  </span>
                </div>
                <Metric label="Причина" value={symbolReasonLabel(item.reason)} />
                <Metric label="Closed (окно)" value={item.closed_count ?? 0} />
                <Metric label="Риск ×" value={item.risk_multiplier} />
                <Metric label="Чистый итог" value={`${item.total_net_pnl} USDT`} />
                <Metric label="Провал сетапа" value={item.failed_setup_count} />
                <p className="mt-3 text-xs text-yellow-50/70">{item.action}</p>
              </div>
            ))}
          </div>
        </section>

        {/* (#mfe-mae-2026-07-10) MFE/MAE по символам × regime + динамика — замена
            ручного мониторинга по Telegram-отчётам. */}
        <section className="rounded-2xl border border-cyan-900/70 bg-cyan-950/10 p-5">
          <div className="mb-4 flex flex-col gap-2 md:flex-row md:items-center md:justify-between">
            <div>
              <h2 className="text-xl font-semibold text-cyan-200">MFE / MAE по режимам</h2>
              <p className="text-sm text-cyan-100/60">
                MFE — пиковый ход в плюс, MAE — пиковая просадка. Edge = MFE/|MAE| (качество входов),
                Capture — доля пика, забранная закрытием (качество выходов). Выборка: {mfeMae?.sample_count ?? "—"} закрытых.
              </p>
            </div>
            <label className="text-sm text-cyan-100/70">
              Окно
              <select
                value={mfeWindow}
                onChange={(e) => setMfeWindow(e.target.value)}
                className="ml-2 rounded-xl border border-cyan-800 bg-black/40 px-3 py-2 text-cyan-100 outline-none focus:border-cyan-400"
              >
                <option value="24">24 часа</option>
                <option value="72">3 дня</option>
                <option value="168">7 дней</option>
                <option value="720">30 дней</option>
                <option value="all">вся история</option>
              </select>
            </label>
          </div>

          {!mfeMae && <p className="text-sm text-cyan-100/50">Нет данных (эндпоинт недоступен или нет закрытий в окне).</p>}

          {mfeMae && (
            <div className="space-y-6">
              <div>
                <h3 className="mb-2 text-sm font-semibold uppercase tracking-wide text-cyan-100/50">По режимам</h3>
                <div className="space-y-1">
                  {(mfeMae.by_regime || []).map((r: any) => (
                    <MfeMaeRow key={r.regime} label={r.regime} item={r} maxAbs={mfeScale(mfeMae)} />
                  ))}
                </div>
              </div>

              <div>
                <h3 className="mb-2 text-sm font-semibold uppercase tracking-wide text-cyan-100/50">Символ × режим</h3>
                <div className="space-y-1">
                  {(mfeMae.by_symbol_regime || []).map((r: any) => (
                    <MfeMaeRow key={`${r.symbol}|${r.regime}`} label={`${r.symbol.replace("/USDT", "")} · ${r.regime}`} item={r} maxAbs={mfeScale(mfeMae)} />
                  ))}
                </div>
              </div>

              {(mfeMae.daily || []).length >= 2 && (
                <div>
                  <h3 className="mb-2 text-sm font-semibold uppercase tracking-wide text-cyan-100/50">
                    Динамика по дням (avg MFE — зелёная, avg MAE — красная, Capture % — пунктир)
                  </h3>
                  <DailyDynamics daily={mfeMae.daily} />
                </div>
              )}
            </div>
          )}
        </section>

        {/* (#depth-failopen-2026-07-27) Depth-гейт устроен fail-open: при обрыве
            WS-фида вход проходит БЕЗ подтверждения потоком, и проверка отключается
            молча. Счётчик, по которому решение можно принять на статистике. */}
        {depthCoverage?.status === "ok" && (
          <section className="rounded-2xl border border-sky-900/70 bg-sky-950/10 p-5">
            <div className="mb-4">
              <h2 className="text-xl font-semibold text-sky-200">Входы без подтверждения стаканом</h2>
              <p className="text-sm text-sky-100/60">
                Depth-гейт fail-open: если WS-фид молчал, вход проходит вслепую. Выборка: последние{" "}
                {depthCoverage.sample_limit} закрытых.
              </p>
            </div>
            <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
              <DepthBucket title="С подтверждением потоком" data={depthCoverage.with_depth_confirmation} tone="ok" />
              <DepthBucket title="Без подтверждения (fail-open)" data={depthCoverage.without_depth_confirmation} tone="warn" />
            </div>
            {(depthCoverage.without_depth_confirmation?.count ?? 0) > 0 && (
              <p className="mt-3 text-xs text-sky-100/50">
                id: {(depthCoverage.unverified_signal_ids || []).map((v: any) => `#${v}`).join(", ")}. Малая выборка
                решением не является — метрика копится.
              </p>
            )}
          </section>
        )}

        <section className="rounded-2xl border border-red-900/70 bg-red-950/20 p-5">
          <div className="mb-4 flex flex-col gap-2 md:flex-row md:items-center md:justify-between">
            <div>
              <h2 className="flex items-center gap-2 text-xl font-semibold text-red-200">
                Failed setup root cause
                {/* (#root-cause-recency-2026-07-10) Причина не живая → это архив, не алерт */}
                {rootCause?.is_active === false && (
                  <span className="rounded-lg bg-slate-700 px-2 py-0.5 text-xs font-semibold text-slate-200">
                    исторический хвост
                  </span>
                )}
                {rootCause?.is_active === true && (
                  <span className="rounded-lg bg-red-600 px-2 py-0.5 text-xs font-semibold text-white">
                    активна (7д: {rootCause?.recent_count_7d})
                  </span>
                )}
              </h2>
              <p className="text-sm text-red-100/60">
                Где именно утёк PnL по failed_setup_exit. Выборка: последние {rootCause?.sample_closed_signals ?? "—"} закрытых (вся история).
                {rootCause?.last_occurrence_at && (
                  <> Последний случай: {String(rootCause.last_occurrence_at).slice(0, 10)}.</>
                )}
              </p>
            </div>
            <div className="text-right text-sm text-red-100/70">
              <div>{rootCause?.target_count ?? 0} / {rootCause?.sample_closed_signals ?? 0} closed</div>
              <div className="font-semibold text-red-200">{rootCause?.target_share_pct ?? 0}% share</div>
            </div>
          </div>

          <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
            <div className="rounded-xl border border-red-900/60 bg-black/20 p-4">
              <h3 className="mb-3 font-semibold text-red-100">Худшие символы</h3>
              {(rootCause?.worst_symbols || []).slice(0, 5).map((item: any) => (
                <Metric key={item.key} label={`${item.key} (${item.count})`} value={`${item.net_pnl_usdt} USDT`} />
              ))}
            </div>

            <div className="rounded-xl border border-red-900/60 bg-black/20 p-4">
              <h3 className="mb-3 font-semibold text-red-100">Утечки в сопровождении</h3>
              <Metric label="Positive→Negative" value={`${rootCause?.metrics?.positive_then_negative_rate ?? 0}%`} />
              <Metric label="Ср. MFE" value={`${rootCause?.metrics?.avg_mfe_pct ?? "-"}%`} />
              <Metric label="Ср. недобор" value={`${rootCause?.metrics?.avg_missed_profit_pct ?? "-"}%`} />
              <Metric label="Net по причине (вся выборка)" value={`${rootCause?.target_net_pnl_usdt ?? 0} USDT`} />
            </div>

            <div className="rounded-xl border border-red-900/60 bg-black/20 p-4">
              <h3 className="mb-3 font-semibold text-red-100">Что делать</h3>
              <div className="space-y-2 text-sm text-red-50/80">
                {(rootCause?.recommendations || []).map((item: string, idx: number) => (
                  <div key={idx} className="rounded-lg border border-red-900/50 bg-black/20 p-2">{item}</div>
                ))}
              </div>
            </div>
          </div>
        </section>
    </AppShell>
  );
}

const SYMBOL_REASON_LABELS: Record<string, string> = {
  no_history: "нет закрытий в окне",
  small_history_ok: "мало истории — ок",
  small_history_last_stop_reduce_risk: "после стопа — риск снижен",
  small_history_last_stop_no_change: "после стопа — размер без изменений",
  symbol_near_breakeven_mild_reduce: "около безубытка — лёгкое снижение",
  symbol_gives_back_profit_reduce_risk: "отдаёт прибыль — риск снижен",
  symbol_negative_expectancy_blocked: "отрицательное ожидание — блок",
  symbol_cooldown_losing_streak: "серия убытков — cooldown",
  symbol_cooldown_failed_setup_streak: "серия failed setup — cooldown",
  ok: "ок",
};

function symbolReasonLabel(code: any): string {
  const key = String(code || "");
  return SYMBOL_REASON_LABELS[key] || key || "-";
}

const MFE_WINDOW_LABELS: Record<string, string> = {
  "24": "24ч", "72": "3д", "168": "7д", "720": "30д", all: "вся история",
};

function mfeWindowLabel(value: string): string {
  return MFE_WINDOW_LABELS[value] || `${value}ч`;
}

function MiniStat({ label, value, tone }: { label: string; value: any; tone: "good" | "warn" | "bad" | "neutral" }) {
  const cls =
    tone === "good" ? "text-emerald-300"
      : tone === "warn" ? "text-yellow-300"
        : tone === "bad" ? "text-red-300"
          : "text-emerald-100/80";
  return (
    <div className="rounded-xl border border-violet-900/50 bg-black/20 p-3">
      <div className="text-xs text-violet-100/50">{label}</div>
      <div className={`mt-1 text-xl font-bold ${cls}`}>{value}</div>
    </div>
  );
}

// Масштаб баров: максимум |вклада| среди причин. Бары читаются относительно
// САМОЙ ВЕСОМОЙ причины — так видно пропорцию, а не абсолютные числа.
function reasonScale(data: any): number {
  let m = 1;
  for (const r of data?.items || []) m = Math.max(m, Math.abs(r.sum_net_pnl_usdt || 0));
  return m;
}

function ReasonRow({ item, scale }: { item: any; scale: number }) {
  const net = Number(item.sum_net_pnl_usdt || 0);
  const w = Math.min((Math.abs(net) / scale) * 100, 100);
  const positive = net >= 0;
  return (
    <div className="grid grid-cols-1 items-center gap-2 rounded-lg border border-emerald-950/60 bg-black/20 px-3 py-2 md:grid-cols-[220px_1fr_230px]">
      <div className="truncate text-sm font-semibold text-emerald-100">
        {item.reason} <span className="font-normal text-emerald-100/40">×{item.count}</span>
      </div>
      <div className="flex h-5 items-center">
        <div className="flex h-3 w-1/2 justify-end overflow-hidden rounded-l bg-red-950/30">
          {!positive && <div className="h-full rounded-l bg-red-400/80" style={{ width: `${w}%` }} />}
        </div>
        <div className="h-5 w-px bg-emerald-100/30" />
        <div className="flex h-3 w-1/2 overflow-hidden rounded-r bg-emerald-950/30">
          {positive && <div className="h-full rounded-r bg-emerald-400/80" style={{ width: `${w}%` }} />}
        </div>
      </div>
      <div className="flex flex-wrap gap-x-3 text-xs text-emerald-100/70">
        <span className={positive ? "font-semibold text-emerald-300" : "font-semibold text-red-300"}>
          {net.toFixed(2)} USDT
        </span>
        <span>avg {item.avg_net_pnl_usdt}</span>
        <span className={item.wins === 0 ? "text-red-300" : ""}>
          {item.wins}W / {item.losses}L
        </span>
      </div>
    </div>
  );
}

function ExpectancyList({ title, items, keyName }: { title: string; items: any[]; keyName: string }) {
  const rows = (items || []).filter((r) => (r.count_with_money ?? 0) > 0).slice(0, 10);
  return (
    <div>
      <h3 className="mb-2 text-sm font-semibold uppercase tracking-wide text-violet-100/50">{title}</h3>
      <div className="space-y-1">
        {rows.map((r) => {
          const exp = Number(r.expectancy_usdt ?? 0);
          return (
            <div
              key={String(r[keyName])}
              className={`flex items-center justify-between gap-2 rounded-lg border px-3 py-2 text-sm ${
                r.demote ? "border-red-900/60 bg-red-950/20" : "border-violet-950/60 bg-black/20"
              }`}
            >
              <span className="truncate text-violet-100">
                {String(r[keyName]).replace("/USDT", "").replace("legacy_", "")}
                <span className="ml-1 text-violet-100/40">×{r.count}</span>
              </span>
              <span className="flex shrink-0 items-center gap-3 text-xs">
                <span className="text-violet-100/50">payoff {r.payoff_ratio ?? "—"}</span>
                <span className={exp >= 0 ? "font-semibold text-emerald-300" : "font-semibold text-red-300"}>
                  {exp.toFixed(3)}
                </span>
                {r.demote && <span className="rounded bg-red-800 px-1.5 text-[10px] text-white">понижен</span>}
              </span>
            </div>
          );
        })}
      </div>
    </div>
  );
}

function DepthBucket({ title, data, tone }: { title: string; data: any; tone: "ok" | "warn" }) {
  const border = tone === "warn" ? "border-yellow-900/60" : "border-sky-900/60";
  const count = data?.count ?? 0;
  return (
    <div className={`rounded-xl border ${border} bg-black/20 p-4`}>
      <h3 className="mb-3 font-semibold text-sky-100">{title}</h3>
      <Metric label="Сделок" value={count} />
      <Metric label="Чистый итог" value={`${data?.net_pnl_usdt ?? 0} USDT`} warn={(data?.net_pnl_usdt ?? 0) < 0} />
      <Metric label="Средний результат" value={data?.avg_pnl_usdt != null ? `${data.avg_pnl_usdt} USDT` : "—"} warn={(data?.avg_pnl_usdt ?? 0) < 0} />
      <Metric label="Винрейт" value={data?.winrate_pct != null ? `${data.winrate_pct}%` : "—"} />
    </div>
  );
}

function Panel({ title, icon, children }: { title: string; icon: any; children: any }) {
  return (
    <section className="rounded-2xl border border-emerald-900 bg-black/30 p-5">
      <h2 className="mb-4 flex items-center gap-2 text-xl font-semibold text-emerald-200">
        {icon}
        {title}
      </h2>
      {children}
    </section>
  );
}

function Metric({ label, value, good, warn }: { label: string; value: any; good?: boolean; warn?: boolean }) {
  const valueClass = warn ? "text-yellow-300" : good ? "text-emerald-300" : "text-emerald-200";
  return (
    <div className="flex items-center justify-between border-b border-emerald-950 py-2 text-sm last:border-b-0">
      <span className="text-emerald-100/60">{label}</span>
      <span className={`font-semibold ${valueClass}`}>{value}</span>
    </div>
  );
}

// (#mfe-mae-2026-07-10) Масштаб баров: максимум |MFE|/|MAE| по всем строкам.
function mfeScale(data: any): number {
  let m = 0.5;
  for (const list of [data?.by_regime || [], data?.by_symbol_regime || []]) {
    for (const r of list) {
      m = Math.max(m, Math.abs(r.avg_mfe_pct || 0), Math.abs(r.avg_mae_pct || 0));
    }
  }
  return m;
}

function MfeMaeRow({ label, item, maxAbs }: { label: string; item: any; maxAbs: number }) {
  const mfeW = Math.min(Math.abs(item.avg_mfe_pct || 0) / maxAbs * 100, 100);
  const maeW = Math.min(Math.abs(item.avg_mae_pct || 0) / maxAbs * 100, 100);
  const netCls = (item.net_pnl_usdt ?? 0) < 0 ? "text-red-300" : "text-emerald-300";
  const edgeCls = (item.edge_ratio ?? 0) >= 1.5 ? "text-emerald-300" : (item.edge_ratio ?? 0) >= 1.0 ? "text-yellow-300" : "text-red-300";

  return (
    <div className="grid grid-cols-1 items-center gap-2 rounded-lg border border-cyan-950/60 bg-black/20 px-3 py-2 md:grid-cols-[190px_1fr_260px]">
      <div className="truncate text-sm font-semibold text-cyan-100">
        {label} <span className="font-normal text-cyan-100/40">×{item.count}</span>
      </div>
      {/* Зеркальные бары вокруг нулевой оси: MAE влево (красный), MFE вправо (зелёный) */}
      <div className="flex h-5 items-center">
        <div className="flex h-3 w-1/2 justify-end overflow-hidden rounded-l bg-red-950/30">
          <div className="h-full rounded-l bg-red-400/80" style={{ width: `${maeW}%` }} title={`MAE ${item.avg_mae_pct}%`} />
        </div>
        <div className="h-5 w-px bg-cyan-100/30" />
        <div className="flex h-3 w-1/2 overflow-hidden rounded-r bg-emerald-950/30">
          <div className="h-full rounded-r bg-emerald-400/80" style={{ width: `${mfeW}%` }} title={`MFE ${item.avg_mfe_pct}%`} />
        </div>
      </div>
      <div className="flex flex-wrap gap-x-3 text-xs text-cyan-100/70">
        <span className="text-red-300">{item.avg_mae_pct}%</span>
        <span className={Number(item.avg_mfe_pct) >= 0 ? "text-emerald-300" : "text-red-300"}>{Number(item.avg_mfe_pct) > 0 ? "+" : ""}{item.avg_mfe_pct}%</span>
        <span className={edgeCls}>edge {item.edge_ratio ?? "—"}</span>
        <span>capt {item.capture_rate_pct != null ? `${item.capture_rate_pct}%` : "—"}</span>
        <span className={netCls}>{item.net_pnl_usdt} USDT</span>
      </div>
    </div>
  );
}

function DailyDynamics({ daily }: { daily: any[] }) {
  const W = 720, H = 160, PAD = 28;
  const rows = daily.slice(-30);
  const maxAbs = Math.max(0.5, ...rows.map((d) => Math.max(Math.abs(d.avg_mfe_pct || 0), Math.abs(d.avg_mae_pct || 0))));
  const x = (i: number) => PAD + (i / Math.max(rows.length - 1, 1)) * (W - PAD * 2);
  const y = (v: number) => H / 2 - (v / maxAbs) * (H / 2 - PAD / 2);
  const yCap = (v: number) => H - PAD / 2 - (Math.max(Math.min(v, 100), -100) / 200 + 0.5) * (H - PAD);
  const line = (get: (d: any) => number, fy: (v: number) => number) =>
    rows.map((d, i) => `${i === 0 ? "M" : "L"}${x(i).toFixed(1)},${fy(get(d)).toFixed(1)}`).join(" ");

  return (
    <div className="overflow-x-auto">
      <svg viewBox={`0 0 ${W} ${H}`} className="h-40 w-full min-w-[560px]">
        {/* нулевая ось */}
        <line x1={PAD} y1={H / 2} x2={W - PAD} y2={H / 2} stroke="rgba(148,233,213,0.25)" strokeDasharray="3 3" />
        <text x={4} y={y(maxAbs) + 4} fill="rgba(148,233,213,0.5)" fontSize="10">+{maxAbs.toFixed(1)}%</text>
        <text x={4} y={H / 2 + 4} fill="rgba(148,233,213,0.5)" fontSize="10">0</text>
        <text x={4} y={y(-maxAbs) + 4} fill="rgba(148,233,213,0.5)" fontSize="10">−{maxAbs.toFixed(1)}%</text>
        <path d={line((d) => d.avg_mfe_pct || 0, y)} fill="none" stroke="rgb(52,211,153)" strokeWidth="2" />
        <path d={line((d) => d.avg_mae_pct || 0, y)} fill="none" stroke="rgb(248,113,113)" strokeWidth="2" />
        <path d={line((d) => d.capture_rate_pct ?? 0, yCap)} fill="none" stroke="rgba(103,232,249,0.8)" strokeWidth="1.5" strokeDasharray="5 4" />
        {rows.map((d, i) => (
          <g key={d.date}>
            <circle cx={x(i)} cy={y(d.avg_mfe_pct || 0)} r="2.5" fill="rgb(52,211,153)" />
            <circle cx={x(i)} cy={y(d.avg_mae_pct || 0)} r="2.5" fill="rgb(248,113,113)" />
            {(i % Math.ceil(rows.length / 8) === 0 || i === rows.length - 1) && (
              <text x={x(i)} y={H - 2} textAnchor="middle" fill="rgba(148,233,213,0.5)" fontSize="9">
                {String(d.date).slice(5)}
              </text>
            )}
          </g>
        ))}
      </svg>
    </div>
  );
}

function StatCard({ title, value, good, warn, danger, note }: { title: string; value: any; good?: boolean; warn?: boolean; danger?: boolean; note?: string }) {
  const valueClass = danger
    ? "text-red-300"
    : warn
      ? "text-yellow-300"
      : good
        ? "text-emerald-300"
        : "text-emerald-200";

  return (
    <div className="rounded-2xl border border-emerald-900 bg-black/30 p-5">
      <div className="text-sm text-emerald-100/60">{title}</div>
      <div className={`mt-2 text-2xl font-bold ${valueClass}`}>{value}</div>
      {note && <div className="mt-2 text-xs text-yellow-200/80">{note}</div>}
    </div>
  );
}
