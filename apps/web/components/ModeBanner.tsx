"use client";

import { useEffect, useRef, useState } from "react";
import { apiGet } from "../lib/api";
import { useVisiblePolling } from "../lib/useVisiblePolling";

// (#bury-cascade-2026-12-28) Деньгами торгует только Дончиан: режим — самый
// «денежный» среди книг в торговле (хоть одна в live → LIVE и т. д.).
type LiveState = {
  effective_mode?: string;      // off | dry_run | live
  configured_mode?: string;
  enable_live_orders?: boolean; // DONCHIAN_LIVE_ENABLED
  execution_market?: string;
  active_exchange?: string;
  books?: Record<string, { configured_mode?: string; effective_mode?: string; blockers?: number; error?: string }>;
};

const TF_LABEL: Record<string, string> = { "1w": "W1", "1d": "D1", "4h": "H4", "1h": "H1", "15m": "M15", "5m": "M5" };
const MODE_LABEL: Record<string, string> = { paper: "бумага", dry_run: "dry run", live: "LIVE" };

// Визуальная схема режима. LIVE — красный (реальные деньги), DRY-RUN — янтарь
// (живой путь логируется, но ордера не уходят), PAPER — спокойный изумруд.
//
// (#ui-audit-2026-09-03) Подпись LIVE строится функцией, а не константой:
// раньше в ней была зашита строка «реальные ордера на HTX». С OKX как
// переключаемой биржей это превратилось в ложь на самом ответственном месте
// интерфейса — баннер называл бы не ту биржу, на которой уходят настоящие
// деньги. Биржу берём из /live/state, а не из предположения.
//
// (#exchange-default-2026-09-07) И по той же причине убран фолбэк `|| "htx"`
// ниже. Он возвращал ровно ту ложь, от которой избавлялись 03.09: при
// отсутствии поля баннер LIVE уверенно называл HTX, тогда как ордера уходят на
// OKX. Неизвестная биржа обязана читаться как неизвестная — на элементе, где
// речь о настоящих деньгах, догадка хуже прочерка.
const STYLES: Record<string, { label: string; sub: (ex: string | null) => string; cls: string; dot: string }> = {
  live: {
    label: "LIVE",
    sub: (ex) => ex
      ? `реальные ордера на ${ex} — настоящие деньги`
      : "реальные ордера — настоящие деньги, БИРЖА НЕ УКАЗАНА",
    cls: "border-red-500/70 bg-red-950/70 text-red-100",
    dot: "bg-red-400 animate-pulse",
  },
  dry_run: {
    label: "DRY-RUN",
    sub: () => "живой путь логируется, ордера НЕ отправляются",
    cls: "border-amber-500/60 bg-amber-950/60 text-amber-100",
    dot: "bg-amber-400",
  },
  off: {
    label: "PAPER",
    sub: () => "бумажная симуляция — биржа не задействована",
    cls: "border-emerald-700/60 bg-emerald-950/50 text-emerald-100",
    dot: "bg-emerald-400",
  },
};

export default function ModeBanner() {
  const [state, setState] = useState<LiveState | null>(null);
  const [err, setErr] = useState(false);

  const aliveRef = useRef(true);
  useEffect(() => () => { aliveRef.current = false; }, []);

  useVisiblePolling(async () => {
    try {
      const data = await apiGet("/live/state");
      if (aliveRef.current) { setState(data); setErr(false); }
    } catch {
      if (aliveRef.current) setErr(true);
    }
  }, 30000); // 30s — режим меняется редко

  if (err || !state) return null; // бэк без эндпоинта / недоступен → не мешаем

  const mode = String(state.effective_mode || "off").toLowerCase();
  const s = STYLES[mode] || STYLES.off;
  const exchange = state.active_exchange ? String(state.active_exchange).toUpperCase() : null;

  return (
    <div className={`sticky top-0 z-30 flex flex-wrap items-center justify-between gap-2 rounded-2xl border px-4 py-2 text-sm font-semibold shadow-lg ${s.cls}`}>
      <div className="flex items-center gap-2">
        <span className={`inline-block h-2.5 w-2.5 rounded-full ${s.dot}`} />
        <span className="text-base font-extrabold tracking-wide">{s.label}</span>
        <span className="opacity-80">{s.sub(exchange)}</span>
      </div>
      <div className="flex items-center gap-3 text-xs opacity-75">
        {/* Биржа — на каждой странице: переключение ACTIVE_EXCHANGE меняет то,
            куда уходят ордера, и это не должно быть видно только на Health. */}
        <span className="rounded bg-black/30 px-1.5 py-0.5 font-bold">{exchange ?? "—"}</span>
        {Object.entries(state.books || {}).map(([tf, b]) => (
          <span key={tf} title={b.blockers ? `блокеров перехода в live: ${b.blockers}` : undefined}>
            {TF_LABEL[tf] || tf}: {b.error ? "ошибка" : MODE_LABEL[String(b.effective_mode)] || b.effective_mode || "—"}
          </span>
        ))}
        <span>market: {state.execution_market ?? "—"}</span>
        {mode !== "live" && state.enable_live_orders === false && (
          <span className="opacity-70">(live Дончиана выключен флагом)</span>
        )}
      </div>
    </div>
  );
}
