"use client";

import { useEffect, useState } from "react";
import { RefreshCw, Brain, Play } from "lucide-react";
import AppShell from "../../components/AppShell";
import { apiGet, apiPost } from "../../lib/api";

const MODE_COLOR: Record<string, string> = {
  off: "bg-slate-700 text-white",
  shadow: "bg-cyan-700 text-white",
  advisory: "bg-yellow-500 text-black",
  full_auto: "bg-emerald-500 text-black",
};

// (#ml-blend-contract-2026-09-07) Контракт режимов приведён в исполнение.
// 06.09 здесь стояла оговорка, что «не влияет» неверно: MLScorer подмешивался
// в уверенность с весом 0.3 при ЛЮБОМ режиме, включая off, а уверенность гейтит
// вход и задаёт грейд. 07.09 смешивание поставлено под эффективный режим и
// работает только в full_auto — подписи ниже снова описывают то, что есть.
const MODE_HINT: Record<string, string> = {
  off: "ML не участвует в решениях: ни гейта, ни сайзинга, ни вклада в уверенность.",
  shadow: "ML считает ml_score, пишет его рядом с сигналом и в план — но ни на одно решение не влияет. Наблюдаем прогноз против факта.",
  advisory: "ML рекомендует (take/skip) и это видно на карточке; решение остаётся за правилами. В уверенность он не вмешивается.",
  full_auto: "ML гейтит вход, масштабирует размер в пределах guardrails и подмешивается в уверенность весом 0.3. Единственный режим, где он трогает сделки.",
};

const SHADOW_VERDICT: Record<string, { label: string; cls: string }> = {
  edge_visible: { label: "есть сигнал", cls: "bg-emerald-600 text-white" },
  weak_signal: { label: "слабый сигнал", cls: "bg-yellow-500 text-black" },
  no_edge_yet: { label: "пока нет края", cls: "bg-slate-600 text-white" },
  insufficient_sample: { label: "мало выборки", cls: "bg-slate-700 text-white" },
  // (#ml-shadow-version-2026-11-24) Вердикты сегментации по версии модели.
  // Без ключей в карте фолбэк показывает сырую строку серым — и «ждём когорту»
  // выглядит как поломка, а не как честное отсутствие данных.
  waiting_for_current_cohort: { label: "ждём когорту текущей версии", cls: "bg-slate-700 text-white" },
  cohort_accumulating:        { label: "когорта набирается",            cls: "bg-amber-500/20 text-amber-300" },  
};

export default function MLPage() {
  const [status, setStatus] = useState<any>(null);
  const [shadow, setShadow] = useState<any>(null);
  const [loading, setLoading] = useState(false);
  const [training, setTraining] = useState(false);
  const [trainResult, setTrainResult] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);

  async function load() {
    setLoading(true);
    setErr(null);
    try {
      const [st, sh] = await Promise.all([
        apiGet("/ml/status"),
        apiGet("/ml/shadow-report").catch(() => null),
      ]);
      setStatus(st);
      setShadow(sh);
    } catch (e: any) {
      setErr(String(e?.message || e));
    } finally {
      setLoading(false);
    }
  }

  async function train() {
    setTraining(true);
    setTrainResult(null);
    try {
      setTrainResult(await apiPost("/ml/train"));
      await load();
    } catch (e: any) {
      setTrainResult({ status: "error", error: String(e?.message || e) });
    } finally {
      setTraining(false);
    }
  }

  useEffect(() => {
    load();
  }, []);

  // Правильно: проверяем effective_mode, затем ml_mode (для совместимости), затем off
  const mode = String(status?.effective_mode || status?.ml_mode || "off");
  const model = status?.model || {};
  const metrics = model?.metrics || {};
  const ready = !!model?.model_exists;

  return (
    <AppShell>
      <div className="flex items-center justify-between">
        <h1 className="flex items-center gap-2 text-2xl font-bold text-emerald-50">
          <Brain className="h-6 w-6 text-emerald-400" /> ML-слой
        </h1>
        <button
          onClick={load}
          className="flex items-center gap-2 rounded-2xl bg-emerald-900/60 px-4 py-2 text-sm font-semibold text-emerald-100 hover:bg-emerald-800"
        >
          <RefreshCw className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} /> Обновить
        </button>
      </div>

      {err && (
        <div className="mt-4 rounded-2xl border border-red-800 bg-red-950/40 p-4 text-sm text-red-200">
          {err}
        </div>
      )}

      <div className="mt-6 grid gap-4 md:grid-cols-2">
        {/* Режим */}
        <div className="rounded-3xl border border-emerald-900/60 bg-slate-950/60 p-5">
          <div className="text-xs uppercase tracking-wide text-emerald-100/50">Режим (ML_MODE)</div>
          <div className="mt-2">
            <span className={`rounded-xl px-3 py-1 text-sm font-bold ${MODE_COLOR[mode] || "bg-slate-700 text-white"}`}>
              {mode}
            </span>
          </div>
          <p className="mt-3 text-sm text-emerald-100/70">{MODE_HINT[mode] || ""}</p>
          <p className="mt-3 text-xs text-emerald-100/40">
            Смена режима — через env <code>ML_MODE</code> (off / shadow / advisory / full_auto).
            {" "}В этой сборке дефолт — <b>shadow</b>, а не off.
          </p>
        </div>

        {/* Модель */}
        <div className="rounded-3xl border border-emerald-900/60 bg-slate-950/60 p-5">
          <div className="flex items-center justify-between">
            <div className="text-xs uppercase tracking-wide text-emerald-100/50">Мета-лейблер</div>
            <span className={`rounded-lg px-2 py-1 text-xs font-semibold ${ready ? "bg-emerald-700 text-white" : "bg-orange-700 text-white"}`}>
              {ready ? "готова" : "не обучена"}
            </span>
          </div>
          <dl className="mt-3 space-y-1 text-sm">
            <Row k="Обучена" v={model?.trained_at ? String(model.trained_at).slice(0, 19).replace("T", " ") : "—"} />
            <Row k="Сделок в обучении" v={model?.samples ?? "—"} />
            <Row k="Нужно минимум" v={model?.min_train_samples ?? "—"} />
            <Row k="Winrate выборки" v={model?.win_rate != null ? `${model.win_rate}%` : "—"} />
            {/* (#ml-honest-metrics-2026-08-03) AUC подсвечивается зелёным только
                когда он посчитан на достаточном числе положительных примеров.
                Замер 03.08: val_auc 0.7588 при val_positives ~12 и live AUC
                0.5702 — числа неразличимы, но зелёный цвет говорил обратное. */}
            <Row
              k="Валидация AUC"
              v={
                metrics?.val_auc != null
                  ? `${metrics.val_auc}${metrics?.auc_is_reliable === false ? " ±0.15" : ""}`
                  : "—"
              }
              highlight={metrics?.val_auc != null && metrics.val_auc > 0.6 && metrics?.auc_is_reliable === true}
              warn={metrics?.auc_is_reliable === false}
            />
            {/* Точность без доли большинства бессмысленна: при 19.84%
                положительных «всегда нет» даёт те же 0.80. */}
            <Row
              k="Валидация Acc"
              v={
                metrics?.val_acc != null
                  ? `${metrics.val_acc}${
                      metrics?.baseline_acc != null ? ` (большинство ${metrics.baseline_acc})` : ""
                    }`
                  : "—"
              }
              warn={metrics?.acc_beats_baseline != null && metrics.acc_beats_baseline <= 0.02}
            />
            <Row
              k="Событий на признак"
              v={
                metrics?.events_per_feature != null
                  ? `${metrics.events_per_feature} (${metrics.positives ?? "?"} на ${metrics.features_used ?? "?"})`
                  : "—"
              }
              warn={metrics?.events_per_feature != null && metrics.events_per_feature < 10}
            />
            <Row k="Метка" v={model?.label_kind ?? "—"} />
          </dl>

          {/* Предупреждения из бэкенда — то, из-за чего цифрам выше нельзя верить. */}
          {Array.isArray(metrics?.warnings) && metrics.warnings.length > 0 && (
            <ul className="mt-3 space-y-1 rounded-xl border border-amber-500/30 bg-amber-500/5 p-3 text-xs text-amber-200/90">
              {metrics.warnings.map((w: string, i: number) => (
                <li key={i}>⚠ {w}</li>
              ))}
            </ul>
          )}

          {/* (#audit-2026-08-27) Воронка последней попытки train() — раньше была
              видна только в разовом ответе кнопки. Без неё "не обучена" неотличимо
              от "суточный auto-retrain не запускается": на деле он может честно
              пытаться каждый день и каждый раз упираться в один и тот же фильтр. */}
          {!ready && model?.last_attempt && (
            <div className="mt-3 rounded-xl border border-orange-500/30 bg-orange-500/5 p-3 text-xs text-orange-100/90">
              <div className="mb-1 font-semibold text-orange-200">
                Последняя попытка обучения ({String(model.last_attempt.attempted_at || "").slice(0, 19).replace("T", " ") || "—"}):
                {" "}{model.last_attempt.status}
              </div>
              {model.last_attempt.message && <div className="mb-2">{model.last_attempt.message}</div>}
              {model.last_attempt.status === "insufficient_data" && (
                <div className="grid grid-cols-2 gap-x-4 gap-y-0.5 md:grid-cols-3">
                  <Row k="Прочитано строк" v={model.last_attempt.rows_total ?? "—"} />
                  <Row k="Размечено" v={`${model.last_attempt.samples ?? "—"} / ${model.last_attempt.needed ?? "—"}`} />
                  <Row k="Фантомных" v={model.last_attempt.dropped?.phantom ?? 0} />
                  <Row k="Режим отключён" v={model.last_attempt.dropped?.regime_off ?? 0} />
                  <Row k="Старше окна" v={model.last_attempt.dropped?.too_old ?? 0} />
                  <Row k="Без P&L" v={model.last_attempt.label_drop?.no_pnl ?? 0} />
                  <Row k="Без планового риска" v={model.last_attempt.label_drop?.no_risk ?? 0} />
                </div>
              )}
            </div>
          )}
          <button
            onClick={train}
            disabled={training}
            className="mt-4 flex items-center gap-2 rounded-2xl bg-emerald-500 px-4 py-2 text-sm font-bold text-slate-950 hover:bg-emerald-400 disabled:opacity-50"
          >
            <Play className={`h-4 w-4 ${training ? "animate-pulse" : ""}`} /> {training ? "Обучаю…" : "Обучить сейчас"}
          </button>
        </div>
      </div>

      {/* (#ml-blend-contract-2026-09-07) Что именно даёт каждый режим — рядом с
          самим переключателем. Слово «shadow» само по себе читается как
          «безопасно наблюдаем», и один раз это уже было неправдой. */}
      <div className="mt-4 rounded-3xl border border-emerald-900/60 bg-slate-950/60 p-5">
        <div className="text-xs uppercase tracking-wide text-emerald-100/50">
          Что режим разрешает ML
        </div>
        <div className="mt-3 overflow-x-auto">
          <table className="w-full min-w-[520px] text-left text-sm">
            <thead className="text-xs uppercase text-emerald-100/40">
              <tr>
                <th className="py-1 pr-3">Режим</th>
                <th className="pr-3">Считает</th>
                <th className="pr-3">Виден</th>
                <th className="pr-3">Гейт входа</th>
                <th className="pr-3">Размер</th>
                <th>Вклад в уверенность</th>
              </tr>
            </thead>
            <tbody className="text-emerald-100/80">
              {[
                ["off", "—", "—", "—", "—", "—"],
                ["shadow", "да", "да", "—", "—", "—"],
                ["advisory", "да", "да, с рекомендацией", "—", "—", "—"],
                ["full_auto", "да", "да", "да", "да", "вес 0.3"],
              ].map((row) => (
                <tr key={row[0]} className={"border-t border-emerald-950 " + (row[0] === mode ? "bg-emerald-950/40" : "")}>
                  <td className="py-1 pr-3 font-semibold text-emerald-200">{row[0]}</td>
                  {row.slice(1).map((cell, i) => (
                    <td key={i} className={"pr-3 " + (cell === "—" ? "text-emerald-100/30" : "")}>{cell}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="mt-3 text-xs text-emerald-100/50">
          До 07.09 последний столбец действовал во всех строках: MLScorer подмешивался в
          уверенность независимо от режима, а уверенность гейтит вход и задаёт грейд. У сигнала
          #479 она после этого шага составила 60.02 при пороге 60.0 — шаг решал, быть сделке или
          нет. Сейчас смешивание считается всегда и записывается в план полем{" "}
          <code>ml_blend.applied</code>, но применяется только в full_auto.
        </p>
        <p className="mt-2 text-xs text-emerald-100/40">
          Режим берётся эффективный: при слабом или протухшем AUC контроллер сам понижает
          full_auto и advisory до shadow, и смешивание вместе с ними.
        </p>
      </div>

      {/* Guardrails / параметры */}
      <div className="mt-4 rounded-3xl border border-emerald-900/60 bg-slate-950/60 p-5">
        <div className="text-xs uppercase tracking-wide text-emerald-100/50">Guardrails (full_auto)</div>
        <div className="mt-2 grid grid-cols-2 gap-2 text-sm md:grid-cols-3">
          <Row k="Мин. ml_score для входа" v={status?.min_score_to_trade ?? "—"} />
          <Row k="Множитель размера" v={status?.size_mult_range ? `${status.size_mult_range[0]}–${status.size_mult_range[1]}×` : "—"} />
        </div>
      </div>

      {/* Shadow: прогноз vs факт */}
      <div className="mt-4 rounded-3xl border border-cyan-900/60 bg-slate-950/60 p-5">
        <div className="flex items-center justify-between">
          <div className="text-xs uppercase tracking-wide text-cyan-100/60">Shadow — прогноз vs факт (на сделки не влияет)</div>
          {shadow?.status === "ok" && (
            <span className={`rounded-lg px-2 py-1 text-xs font-bold ${SHADOW_VERDICT[shadow.verdict]?.cls || "bg-slate-700 text-white"}`}>
              {SHADOW_VERDICT[shadow.verdict]?.label || shadow.verdict}
            </span>
          )}
        </div>

        {shadow?.status === "ok" ? (
          <div className="mt-3 space-y-4">
            <div className="grid grid-cols-2 gap-2 text-sm md:grid-cols-4">
              <Row k="Закрытых со score" v={shadow.scored_closed} />
              <Row k="Когорта текущей версии"
                   v={shadow.cohort ? `${shadow.cohort.current_n} / ${shadow.cohort.needed_for_verdict}` : "—"} />
              <Row k="Версия фич когорты" v={shadow.cohort?.current_version ?? "—"} />
              <Row k="Legacy (справочно)" v={shadow.cohort?.legacy_n ?? "—"} />              
              <Row
                k={`AUC vs ${shadow.train_label_kind || "train label"}`}
                v={shadow.live_auc_vs_train_label ?? "—"}
                highlight={shadow.live_auc_vs_train_label != null && shadow.live_auc_vs_train_label >= 0.55}
              />
              <Row k="Live AUC (vs is_win)" v={shadow.live_auc ?? "—"} highlight={shadow.live_auc != null && shadow.live_auc >= 0.55} />
              <Row k="Базовый winrate" v={`${shadow.base_winrate_pct}%`} />
              <Row k="Порог входа" v={shadow.threshold} />
            </div>
            <p className="text-[11px] text-cyan-100/40">
              Модель обучена предсказывать <code>{shadow.train_label_kind}</code>, не is_win — решение
              (бейдж вверху) принимается по левой AUC. Live AUC (vs is_win) оставлен для сравнения и
              может расходиться, т.к. это другая цель.
            </p>

            <div>
              <div className="mb-2 text-xs font-semibold text-cyan-200">Калибровка по ml_score (выше score → должен быть выше winrate)</div>
              <div className="overflow-x-auto">
                <table className="w-full min-w-[420px] text-left text-xs">
                  <thead className="text-cyan-100/50">
                    <tr><th className="py-1 pr-3">Диапазон score</th><th className="pr-3">N</th><th className="pr-3">Winrate (is_win)</th><th className="pr-3">{shadow.train_label_kind || "train label"}</th><th className="pr-3">avg score</th><th>Net PnL</th></tr>
                  </thead>
                  <tbody>
                    {(shadow.buckets || []).map((b: any, i: number) => (
                      <tr key={i} className="border-t border-cyan-950/60">
                        <td className="py-1 pr-3 font-mono text-cyan-100/80">{b.range}</td>
                        <td className="pr-3">{b.count}</td>
                        <td className={"pr-3 " + ((b.winrate_pct ?? 0) >= 50 ? "text-emerald-300" : "text-emerald-100/70")}>{b.winrate_pct == null ? "—" : `${b.winrate_pct}%`}</td>
                        <td className={"pr-3 " + ((b.train_label_winrate_pct ?? 0) >= 50 ? "text-emerald-300" : "text-emerald-100/70")}>{b.train_label_winrate_pct == null ? "—" : `${b.train_label_winrate_pct}%`}</td>
                        <td className="pr-3 text-cyan-100/60">{b.avg_score ?? "—"}</td>
                        <td className={(b.net_pnl_usdt ?? 0) < 0 ? "text-red-300" : "text-emerald-300"}>{b.net_pnl_usdt}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>

            <div className="rounded-xl border border-cyan-900/50 bg-black/30 p-3 text-xs">
              <div className="mb-1 font-semibold text-cyan-200">Если бы full_auto резал score &lt; {shadow.threshold}</div>
              <div className="grid grid-cols-2 gap-x-4 gap-y-1 md:grid-cols-3">
                <Row k="Взято" v={`${shadow.threshold_impact?.taken_count} (wr ${shadow.threshold_impact?.taken_winrate_pct ?? "—"}%)`} />
                <Row k="Отрезано" v={`${shadow.threshold_impact?.skipped_count} (wr ${shadow.threshold_impact?.skipped_winrate_pct ?? "—"}%)`} />
                <Row k="Net на сделку: взято / отрезано" v={`${shadow.threshold_impact?.taken_mean_net_usdt ?? "—"} / ${shadow.threshold_impact?.skipped_mean_net_usdt ?? "—"}`} />
                <Row k="Разница, USDT (95% CI)" v={shadow.threshold_impact?.diff_ci95 ? `${shadow.threshold_impact.diff_mean_net_usdt} [${shadow.threshold_impact.diff_ci95[0]}; ${shadow.threshold_impact.diff_ci95[1]}]` : "мало данных"} highlight={(shadow.threshold_impact?.diff_ci95?.[0] ?? -1) > 0} />
                <Row k="Сумма net отрезанных" v={`${shadow.threshold_impact?.skipped_net_usdt} USDT`} />
              </div>
            </div>

            {/* (#economic-criterion-2026-10-21) Сумма net отрезанных положительна у любой убыточной
                книги, поэтому здесь — сравнение верха и низа по score и интервал разницы. */}
            <div className="rounded-xl border border-cyan-900/50 bg-black/30 p-3 text-xs">
              <div className="mb-1 font-semibold text-cyan-200">Верхняя половина score против нижней (net на сделку)</div>
              {shadow.economic?.insufficient ? (
                <div className="text-cyan-100/60">Мало сделок для сравнения.</div>
              ) : (
                <div className="grid grid-cols-2 gap-x-4 gap-y-1 md:grid-cols-3">
                  <Row k={`Верх (n=${shadow.economic?.top_n})`} v={shadow.economic?.top_mean_net ?? "—"} />
                  <Row k={`Низ (n=${shadow.economic?.bottom_n})`} v={shadow.economic?.bottom_mean_net ?? "—"} />
                  <Row k="Разница (95% CI)" v={shadow.economic?.ci95 ? `${shadow.economic.diff_mean_net} [${shadow.economic.ci95[0]}; ${shadow.economic.ci95[1]}]` : "—"} highlight={(shadow.economic?.ci95?.[0] ?? -1) > 0} />
                </div>
              )}
              <p className="mt-2 text-[11px] text-cyan-100/40">
                Зелёное только если нижняя граница интервала выше нуля. Делит медиана score, порог не подбирается.
              </p>
              {Array.isArray(shadow.by_third) && shadow.by_third.length > 0 && (
                <div className="mt-2 text-cyan-100/70">
                  AUC по третям выборки (старые → новые):{" "}
                  {shadow.by_third.map((p: any) => `${p.part}: ${p.auc_vs_train_label ?? "—"} (n=${p.n})`).join(" · ")}
                </div>
              )}
            </div>
          </div>
        ) : (
          <p className="mt-3 text-sm text-cyan-100/60">
            {shadow?.message || "Нет данных. Включи ML_MODE=shadow после обучения — здесь появится калибровка прогноза против факта."}
          </p>
        )}
      </div>

      {trainResult && (
        <div className="mt-4 rounded-3xl border border-emerald-900/60 bg-slate-950/60 p-5">
          <div className="text-xs uppercase tracking-wide text-emerald-100/50">Результат обучения</div>
          <pre className="mt-2 overflow-x-auto rounded-xl bg-black/40 p-3 text-xs text-emerald-100/80">
            {JSON.stringify(trainResult, null, 2)}
          </pre>
        </div>
      )}

      <p className="mt-6 text-xs text-emerald-100/40">
        Путь включения: копится датасет → при ≥ минимума «Обучить» → <code>ML_MODE=shadow</code> (ml_score виден
        рядом с сигналами, гейт и сайзинг не трогает) → обгоняет правила → <code>advisory</code> →{" "}
        <code>full_auto</code>. Авто-retrain — раз в сутки.
      </p>
    </AppShell>
  );
}

function Row({ k, v, highlight, warn }: { k: string; v: any; highlight?: boolean; warn?: boolean }) {
  // warn важнее highlight: метрика, которой нельзя верить, не должна быть зелёной,
  // даже если её значение формально высокое.
  const tone = warn ? "text-amber-300" : highlight ? "font-bold text-emerald-300" : "text-emerald-50";
  return (
    <div className="flex items-center justify-between gap-3">
      <span className="text-emerald-100/50">{k}</span>
      <span className={tone}>{String(v)}</span>
    </div>
  );
}
