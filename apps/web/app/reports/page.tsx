"use client";

// (#donchian-signals-2026-12-28) Отчёты по сделкам книг Дончиана и журнал
// сигналов в каналах VIP/FREE. Сигналы каскада (класс, уверенность, TP1/TP2)
// ушли вместе с каскадом; мерило — R: результат к исходному риску сделки.

import { useEffect, useState } from "react";
import AppShell from "../../components/AppShell";
import { apiGet, apiPost } from "../../lib/api";
import { Send, RefreshCw, Trophy, Flame, Radio } from "lucide-react";

type SendKind = "all" | "free" | "vip" | "owner";

export default function ReportsPage() {
  const [period, setPeriod] = useState(24);
  const [summary, setSummary] = useState<any>(null);
  const [signals, setSignals] = useState<any>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [sending, setSending] = useState<SendKind | null>(null);

  async function load(hours = period) {
    setLoading(true);
    setError(null);
    try {
      const [s, sig] = await Promise.all([
        apiGet(`/reports/summary?hours=${hours}`),
        apiGet(`/reports/signals?limit=100`),
      ]);
      setSummary(s);
      setSignals(sig);
    } catch (e: any) {
      setError(e?.message || String(e));
    } finally {
      setLoading(false);
    }
  }

  async function changePeriod(hours: number) {
    setPeriod(hours);
    await load(hours);
  }

  async function sendReport(kind: SendKind) {
    const endpoint: Record<SendKind, string> = {
      all: "/reports/send-all",
      free: "/reports/send-free",
      vip: "/reports/send-vip",
      owner: "/reports/send-owner",
    };
    const target: Record<SendKind, string> = {
      all: "во все каналы: владельцу, FREE и VIP",
      free: "в FREE-канал",
      vip: "в VIP-канал",
      owner: "владельцу",
    };
    if (!window.confirm(`⚠️ Отчёт за ${period}ч будет отправлен ${target[kind]}.\n\nПродолжить?`)) return;

    setSending(kind);
    try {
      const res = await apiPost(`${endpoint[kind]}?hours=${period}`);
      const status = res?.status;
      const text =
        status === "sent"
          ? "Отчёт отправлен"
          : status === "skipped"
            ? "Не отправлено: канал не задан"
            : status === "partial"
              ? "Отправлено не всем: часть каналов не задана"
              : "Сбой отправки — сообщение в журнале доставки, повтор автоматически";
      alert(text);
    } catch (e: any) {
      alert(e?.message || String(e));
    } finally {
      setSending(null);
    }
  }

  useEffect(() => {
    load(24);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const s = summary || {};
  const live = s.live || {};
  const pub = s.public || {};
  const st = signals?.status || s.signals || {};
  const counters = st.counters || {};
  const byTf = Object.entries(s.by_tf || {}) as [string, any][];
  const trades: any[] = s.trades || [];
  const positions: any[] = s.open_positions || [];
  const events: any[] = signals?.events || [];

  return (
    <AppShell>
      <header className="flex flex-col gap-3 md:flex-row md:items-center md:justify-between">
        <div>
          <h1 className="text-3xl font-bold text-emerald-300">Отчёты</h1>
          <p className="text-sm text-emerald-100/70">
            Сделки книг Дончиана и сигналы в каналах VIP/FREE. R — результат к риску сделки: стоп — это −1R.
          </p>
        </div>

        <button
          onClick={() => load()}
          className="flex items-center gap-2 rounded-xl bg-emerald-800 px-4 py-2 font-semibold hover:bg-emerald-700"
        >
          <RefreshCw size={16} />
          {loading ? "Обновление..." : "Обновить"}
        </button>
      </header>

      {error && (
        <div className="rounded-2xl border border-red-900 bg-red-950/40 p-4 text-sm text-red-200">{error}</div>
      )}

      <section className="rounded-2xl border border-emerald-900 bg-black/30 p-5">
        <div className="flex flex-col gap-2 md:flex-row md:items-center md:justify-between">
          <div>
            <h2 className="text-xl font-semibold text-emerald-200">Период</h2>
            <p className="text-sm text-emerald-100/50">Сделки, закрытые за последние {s.hours ?? period}ч</p>
          </div>
          <div className="flex flex-wrap gap-3">
            <PeriodButton active={period === 24} onClick={() => changePeriod(24)}>24 часа</PeriodButton>
            <PeriodButton active={period === 168} onClick={() => changePeriod(168)}>7 дней</PeriodButton>
            <PeriodButton active={period === 720} onClick={() => changePeriod(720)}>30 дней</PeriodButton>
          </div>
        </div>
      </section>

      <section className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <StatCard title="Закрыто" value={s.closed ?? 0} hint={`в плюс ${s.wins ?? 0} · в минус ${s.losses ?? 0}`} />
        <StatCard title="Винрейт" value={`${s.winrate ?? 0}%`} hint="у трендовой системы низкий по построению" />
        <StatCard title="Сумма R" value={fmtR(s.sum_r)} tone={tone(s.sum_r)} hint={`средняя ${fmtR(s.avg_r)}`} />
        <StatCard
          title="Live, USDT"
          value={fmtUsdt(live.pnl_usdt)}
          tone={tone(live.pnl_usdt)}
          hint={`${live.closed ?? 0} сд. · издержки ${fmtUsdt(live.costs_usdt)}`}
        />
      </section>

      <Panel title="Сигналы в каналах" subtitle="Что получают подписчики" icon={<Radio size={18} />}>
        <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
          <InfoBox
            label="Состояние"
            value={
              !st.enabled
                ? "выключены (DONCHIAN_SIGNALS_ENABLED)"
                : !st.vip_configured
                  ? "VIP-канал не задан — сигналы не уходят"
                  : `работают · ${(st.timeframes || []).join(", ") || "-"}${st.free_configured ? " · FREE тоже" : " · FREE не задан"}`
            }
          />
          <InfoBox
            label={`Всего с ${fmtDate(st.since)}`}
            value={`входов ${counters.entry ?? 0} · выходов ${counters.exit ?? 0} · стопов ${counters.stop ?? 0}`}
          />
          <InfoBox
            label={`За ${s.hours ?? period}ч в каналах`}
            value={`закрыто ${pub.closed ?? 0} · в плюс ${pub.wins ?? 0} · ${fmtR(pub.sum_r)}`}
          />
        </div>
        {st.last_sync?.error && (
          <div className="mt-3 rounded-xl border border-red-900 bg-red-950/30 p-3 text-sm text-red-200">
            Последняя сверка: {st.last_sync.error}
          </div>
        )}
      </Panel>

      <section className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <Panel title="Лучшая сделка" subtitle="Максимум R за период" icon={<Trophy size={18} />}>
          <TradePreview trade={s.best} />
        </Panel>
        <Panel title="Худшая сделка" subtitle="Минимум R за период" icon={<Flame size={18} />}>
          <TradePreview trade={s.worst} />
        </Panel>
      </section>

      {byTf.length > 0 && (
        <Panel title="По таймфреймам">
          <Table head={["ТФ", "Закрыто", "В плюс", "Винрейт", "Сумма R", "Средняя R"]}>
            {byTf.map(([tf, v]) => (
              <tr key={tf} className="border-t border-emerald-950">
                <Td>{tf}</Td>
                <Td>{v.closed}</Td>
                <Td>{v.wins}</Td>
                <Td>{v.winrate}%</Td>
                <Td className={rClass(v.sum_r)}>{fmtR(v.sum_r)}</Td>
                <Td className={rClass(v.avg_r)}>{fmtR(v.avg_r)}</Td>
              </tr>
            ))}
          </Table>
        </Panel>
      )}

      <Panel title="Закрытые сделки" subtitle={`Последние ${trades.length} за период`}>
        {trades.length === 0 ? (
          <Empty>Закрытых сделок за период нет</Empty>
        ) : (
          <Table head={["Закрыта", "ТФ", "Монета", "Сторона", "Режим", "Вход → выход", "R", "Ход", "Причина", "В сделке"]}>
            {trades.map((t) => (
              <tr key={t.id} className="border-t border-emerald-950">
                <Td>{fmtDate(t.closed_at)}</Td>
                <Td>{t.tf}</Td>
                <Td>{t.symbol}</Td>
                <Td>{sideLabel(t.side)}</Td>
                <Td>{modeLabel(t.mode)}</Td>
                <Td>{fmtPx(t.entry)} → {fmtPx(t.exit)}</Td>
                <Td className={rClass(t.r)}>{fmtR(t.r)}</Td>
                <Td className={rClass(t.result_pct)}>{fmtPct(t.result_pct)}</Td>
                <Td>{t.reason_label || t.reason || "-"}</Td>
                <Td>{t.hold || "-"}</Td>
              </tr>
            ))}
          </Table>
        )}
      </Panel>

      <Panel title="Открытые позиции" subtitle="≈R — по последней цене книги, без издержек">
        {positions.length === 0 ? (
          <Empty>Открытых позиций нет</Empty>
        ) : (
          <Table head={["Открыта", "ТФ", "Монета", "Сторона", "Режим", "Вход", "Стоп", "≈R", "В каналах"]}>
            {positions.map((p) => (
              <tr key={`${p.tf}-${p.symbol}-${p.opened_at}`} className="border-t border-emerald-950">
                <Td>{fmtDate(p.opened_at)}</Td>
                <Td>{p.tf}</Td>
                <Td>{p.symbol}</Td>
                <Td>{sideLabel(p.side)}</Td>
                <Td>{modeLabel(p.mode)}</Td>
                <Td>{fmtPx(p.entry)}</Td>
                <Td>{fmtPx(p.stop)}</Td>
                <Td className={rClass(p.r_now)}>{fmtR(p.r_now)}</Td>
                <Td>{signalStatusLabel(p.signal_status)}</Td>
              </tr>
            ))}
          </Table>
        )}
      </Panel>

      <Panel title="Сообщения в каналы" subtitle="Последние события сверки">
        {events.length === 0 ? (
          <Empty>Сообщений ещё не было</Empty>
        ) : (
          <Table head={["Время", "Событие", "ТФ", "Монета", "Сторона", "Цена", "R", "VIP", "FREE"]}>
            {events.map((e, i) => (
              <tr key={`${e.at}-${i}`} className="border-t border-emerald-950">
                <Td>{fmtDate(e.at)}</Td>
                <Td>{eventLabel(e.kind)}</Td>
                <Td>{e.tf}</Td>
                <Td>{e.symbol}</Td>
                <Td>{sideLabel(e.side)}</Td>
                <Td>{fmtPx(e.price)}</Td>
                <Td className={rClass(e.r)}>{e.kind === "exit" ? fmtR(e.r) : "-"}</Td>
                <Td>{okLabel(e.vip_ok)}</Td>
                <Td>{okLabel(e.free_ok)}</Td>
              </tr>
            ))}
          </Table>
        )}
      </Panel>

      <section className="rounded-2xl border border-emerald-900 bg-black/30 p-5">
        <div className="mb-4">
          <h2 className="text-xl font-semibold text-emerald-200">Отправка отчётов</h2>
          <p className="text-sm text-emerald-100/50">
            Отчёт за {s.hours ?? period}ч. Владельцу — все сделки; VIP и FREE — только сделки, вход которых ушёл в каналы.
          </p>
        </div>
        <div className="flex flex-wrap gap-3">
          <SendButton label="Во все каналы" tone="indigo" loading={sending === "all"} onClick={() => sendReport("all")} />
          <SendButton label="FREE" tone="sky" loading={sending === "free"} onClick={() => sendReport("free")} />
          <SendButton label="VIP" tone="emerald" loading={sending === "vip"} onClick={() => sendReport("vip")} />
          <SendButton label="Владельцу" tone="purple" loading={sending === "owner"} onClick={() => sendReport("owner")} />
        </div>
      </section>
    </AppShell>
  );
}

function PeriodButton({ active, onClick, children }: { active: boolean; onClick: () => void; children: React.ReactNode }) {
  return (
    <button
      onClick={onClick}
      className={
        active
          ? "rounded-xl border border-emerald-300 bg-emerald-400 px-4 py-2 font-semibold text-black shadow-lg shadow-emerald-900/30"
          : "rounded-xl border border-emerald-900 bg-emerald-950 px-4 py-2 font-semibold text-emerald-100 hover:bg-emerald-900"
      }
    >
      {children}
    </button>
  );
}

function StatCard({ title, value, hint, tone = "neutral" }: { title: string; value: any; hint?: string; tone?: Tone }) {
  return (
    <div className="rounded-2xl border border-emerald-900 bg-black/30 p-5">
      <div className="text-sm text-emerald-100/60">{title}</div>
      <div className={`mt-2 text-2xl font-bold ${toneClass(tone)}`}>{value ?? "-"}</div>
      {hint && <div className="mt-1 text-xs text-emerald-100/50">{hint}</div>}
    </div>
  );
}

function Panel({ title, subtitle, icon, children }: { title: string; subtitle?: string; icon?: React.ReactNode; children: React.ReactNode }) {
  return (
    <div className="rounded-2xl border border-emerald-900 bg-black/30 p-5">
      <div className="mb-4 flex items-start gap-3">
        {icon && <div className="mt-1 text-emerald-300">{icon}</div>}
        <div>
          <h2 className="text-xl font-semibold text-emerald-200">{title}</h2>
          {subtitle && <p className="text-sm text-emerald-100/50">{subtitle}</p>}
        </div>
      </div>
      {children}
    </div>
  );
}

function TradePreview({ trade }: { trade: any }) {
  if (!trade) return <Empty>Нет данных</Empty>;
  return (
    <div className="rounded-2xl border border-emerald-950 bg-black/20 p-4">
      <div className="mb-4 flex items-start justify-between gap-2">
        <div>
          <div className="text-lg font-bold text-emerald-300">
            {trade.symbol} · {sideLabel(trade.side)} · {trade.tf}
          </div>
          <div className="mt-1 text-xs text-emerald-100/50">
            {trade.reason_label || trade.reason || "-"} · {modeLabel(trade.mode)}
          </div>
        </div>
        <div className={`text-right text-xl font-bold ${rClass(trade.r)}`}>
          {fmtR(trade.r)}
          <div className="text-sm">{fmtPct(trade.result_pct)}</div>
        </div>
      </div>
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <InfoBox label="Вход" value={fmtPx(trade.entry)} />
        <InfoBox label="Выход" value={fmtPx(trade.exit)} />
        <InfoBox label="В сделке" value={trade.hold || "-"} />
        <InfoBox label={trade.mode === "live" ? "PnL, USDT" : "PnL книги"} value={fmtUsdt(trade.pnl_usdt)} />
      </div>
      <div className="mt-3 text-xs text-emerald-100/50">
        {fmtDate(trade.opened_at)} → {fmtDate(trade.closed_at)}
      </div>
    </div>
  );
}

function Table({ head, children }: { head: string[]; children: React.ReactNode }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[720px] text-left text-sm">
        <thead>
          <tr className="text-xs text-emerald-100/50">
            {head.map((h) => (
              <th key={h} className="px-2 py-2 font-medium">
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>{children}</tbody>
      </table>
    </div>
  );
}

function Td({ children, className = "" }: { children: React.ReactNode; className?: string }) {
  return <td className={`px-2 py-2 text-emerald-100 ${className}`}>{children}</td>;
}

function InfoBox({ label, value }: { label: string; value: any }) {
  return (
    <div className="rounded-xl border border-emerald-950 bg-black/20 p-3">
      <div className="text-xs text-emerald-100/50">{label}</div>
      <div className="mt-1 break-words text-sm font-semibold text-emerald-100">{value ?? "-"}</div>
    </div>
  );
}

function Empty({ children }: { children: React.ReactNode }) {
  return (
    <div className="rounded-2xl border border-emerald-950 bg-black/20 p-6 text-center text-emerald-100/50">{children}</div>
  );
}

function SendButton({ label, tone, loading, onClick }: { label: string; tone: "indigo" | "sky" | "emerald" | "purple"; loading: boolean; onClick: () => void }) {
  const cls: Record<typeof tone, string> = {
    indigo: "bg-indigo-400 hover:bg-indigo-300",
    sky: "bg-sky-400 hover:bg-sky-300",
    emerald: "bg-emerald-400 hover:bg-emerald-300",
    purple: "bg-purple-400 hover:bg-purple-300",
  };
  return (
    <button
      onClick={onClick}
      disabled={loading}
      className={`flex items-center gap-2 rounded-xl px-4 py-2 font-semibold text-black disabled:cursor-not-allowed disabled:opacity-60 ${cls[tone]}`}
    >
      <Send size={16} />
      {loading ? "Отправка..." : label}
    </button>
  );
}

type Tone = "neutral" | "positive" | "negative";

function tone(v: any): Tone {
  const n = Number(v);
  if (v === null || v === undefined || !Number.isFinite(n) || n === 0) return "neutral";
  return n > 0 ? "positive" : "negative";
}

function toneClass(t: Tone) {
  return t === "positive" ? "text-emerald-300" : t === "negative" ? "text-red-300" : "text-emerald-200";
}

function rClass(v: any) {
  return toneClass(tone(v));
}

function signed(v: any, digits: number, suffix: string) {
  if (v === null || v === undefined || v === "") return "-";
  const n = Number(v);
  if (!Number.isFinite(n)) return String(v);
  return `${n > 0 ? "+" : n < 0 ? "−" : ""}${Math.abs(n).toFixed(digits)}${suffix}`;
}

function fmtR(v: any) {
  return signed(v, 2, "R");
}

function fmtPct(v: any) {
  return signed(v, 1, "%");
}

function fmtUsdt(v: any) {
  return signed(v, 2, " USDT");
}

function fmtPx(v: any) {
  if (v === null || v === undefined || v === "") return "-";
  const n = Number(v);
  if (!Number.isFinite(n)) return String(v);
  const a = Math.abs(n);
  const digits = a >= 1000 ? 1 : a >= 100 ? 2 : a >= 1 ? 4 : a >= 0.01 ? 5 : 8;
  return n.toLocaleString("ru-RU", { maximumFractionDigits: digits });
}

function sideLabel(side: any) {
  return side === "long" ? "LONG" : side === "short" ? "SHORT" : String(side ?? "-");
}

function modeLabel(mode: any) {
  return mode === "live" ? "live" : mode === "dry_run" ? "dry-run" : mode === "paper" ? "бумага" : String(mode ?? "-");
}

function eventLabel(kind: any) {
  return kind === "entry"
    ? "Вход"
    : kind === "exit"
      ? "Выход"
      : kind === "stop"
        ? "Стоп"
        : kind === "partial"
          ? "Частичная фиксация"
          : String(kind ?? "-");
}

function signalStatusLabel(status: any) {
  const labels: Record<string, string> = {
    announced: "да",
    pre: "нет — открыта до включения",
    skipped: "нет — ТФ не в деньгах",
    unproven: "нет — ячейка без accept (бумага)",
    stale: "нет — вход устарел",
  };
  return labels[String(status)] ?? "ещё не сверена";
}

function okLabel(v: any) {
  return v === true ? "✓" : v === false ? "сбой" : "-";
}

function fmtDate(value: any) {
  if (!value) return "-";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return String(value);
  return d.toLocaleString("ru-RU", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
}
