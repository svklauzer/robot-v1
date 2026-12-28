"use client";

/* Обзор (#bury-cascade-2026-12-28).

   28.12 внутридневной каскад, ML, сетка и арбитраж удалены: по выгрузке
   signals.json (1567 сделок, 12.06–28.12) перевеса нет ни у одного движка.
   Торговое ядро — книги Дончиана; здесь их сводка и готовность системы.
   Подробности книги — /donchian, техника — /health. */

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import AppShell from "../components/AppShell";
import { apiGet } from "../lib/api";
import { useVisiblePolling } from "../lib/useVisiblePolling";

const TF_LABEL: Record<string, string> = { "1w": "W1", "1d": "D1", "4h": "H4", "1h": "H1", "15m": "M15", "5m": "M5" };
const MODE: Record<string, string> = { paper: "бумага", dry_run: "dry run", live: "LIVE" };

function modeClass(mode: any): string {
  if (mode === "live") return "text-red-300 font-bold";
  if (mode === "dry_run") return "text-amber-300";
  return "text-emerald-100/70";
}

function fmtR(value: any): string {
  const num = Number(value);
  if (value == null || !Number.isFinite(num)) return "—";
  return `${num >= 0 ? "+" : ""}${num.toFixed(3)}R`;
}

export default function OverviewPage() {
  const [books, setBooks] = useState<any[] | null>(null);
  const [readiness, setReadiness] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);

  const aliveRef = useRef(true);
  useEffect(() => () => { aliveRef.current = false; }, []);

  useVisiblePolling(async () => {
    try {
      const [booksRes, readinessRes] = await Promise.all([
        apiGet("/donchian/books"),
        apiGet("/system/readiness").catch(() => null),
      ]);
      if (!aliveRef.current) return;
      setBooks(booksRes?.books || []);
      setReadiness(readinessRes);
      setErr(null);
    } catch (e: any) {
      if (aliveRef.current) setErr(String(e?.message || e));
    }
  }, 60000);

  const trading = (books || []).filter((b) => b.active);
  const idle = (books || []).filter((b) => !b.active && (b.positions ?? 0) > 0);
  const blockers: string[] = readiness?.blockers || [];
  const warnings: string[] = readiness?.warnings || [];

  return (
    <AppShell>
      <header>
        <h1 className="text-3xl font-bold text-emerald-300">Обзор</h1>
        <p className="mt-2 text-sm text-emerald-100/70">
          Торговое ядро — книги Дончиана. Внутридневной каскад, ML, сетка и арбитраж удалены 28.12:
          перевеса нет ни у одного движка.
        </p>
      </header>

      {err && (
        <div className="rounded-xl border border-red-900/70 bg-red-950/40 p-4 text-sm text-red-200">
          API не ответил: {err}
        </div>
      )}

      <section className="rounded-2xl border border-emerald-900/70 bg-emerald-950/10 p-5">
        <div className="mb-3 flex items-center justify-between">
          <h2 className="text-lg font-semibold text-emerald-200">Книги в торговле</h2>
          <Link href="/donchian" className="text-sm text-sky-300 hover:text-sky-200">
            открыть Дончиан →
          </Link>
        </div>
        {books === null ? (
          <div className="text-sm text-emerald-100/50">Загрузка…</div>
        ) : trading.length === 0 ? (
          <div className="text-sm text-emerald-100/50">Нет книг в DONCHIAN_TIMEFRAMES</div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="text-left text-xs uppercase text-emerald-100/40">
                <tr>
                  <th className="py-2 pr-4">ТФ</th>
                  <th className="py-2 pr-4">Режим</th>
                  <th className="py-2 pr-4">Позиций</th>
                  <th className="py-2 pr-4">Закрыто</th>
                  <th className="py-2 pr-4">Средний R</th>
                  <th className="py-2 pr-4">Ячейки с accept</th>
                </tr>
              </thead>
              <tbody>
                {trading.map((b) => (
                  <tr key={b.tf} className="border-t border-emerald-950">
                    <td className="py-2 pr-4 font-semibold text-emerald-100">{TF_LABEL[b.tf] || b.tf}</td>
                    <td className="py-2 pr-4">
                      <span className="text-emerald-100/50">{MODE[b.configured_mode] || b.configured_mode} → </span>
                      <span className={modeClass(b.effective_mode)}>{MODE[b.effective_mode] || b.effective_mode}</span>
                    </td>
                    <td className="py-2 pr-4">{b.positions ?? 0}</td>
                    <td className="py-2 pr-4">{b.closed ?? 0}</td>
                    <td className={`py-2 pr-4 ${Number(b.avg_r) < 0 ? "text-red-300" : "text-emerald-200"}`}>{fmtR(b.avg_r)}</td>
                    <td className="py-2 pr-4 text-emerald-100/70">{(b.validated_groups || []).join(", ") || "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {idle.length > 0 && (
          <div className="mt-3 text-xs text-emerald-100/50">
            Вне торговли, доводят позиции до выхода:{" "}
            {idle.map((b) => `${TF_LABEL[b.tf] || b.tf} (${b.positions})`).join(", ")}
          </div>
        )}
      </section>

      <section className="rounded-2xl border border-emerald-900/70 bg-emerald-950/10 p-5">
        <div className="mb-3 flex items-center justify-between">
          <h2 className="text-lg font-semibold text-emerald-200">Готовность системы</h2>
          <Link href="/health" className="text-sm text-sky-300 hover:text-sky-200">
            открыть Здоровье →
          </Link>
        </div>
        <div className="text-sm text-emerald-100/80">
          Статус: <span className="font-semibold">{readiness?.status || "—"}</span>
          {" · "}блокеров {blockers.length} · предупреждений {warnings.length}
        </div>
        {blockers.length > 0 && (
          <ul className="mt-2 list-disc pl-5 text-sm text-red-300">
            {blockers.map((b, i) => <li key={i}>{b}</li>)}
          </ul>
        )}
        {warnings.length > 0 && (
          <ul className="mt-2 list-disc pl-5 text-sm text-amber-300">
            {warnings.map((w, i) => <li key={i}>{w}</li>)}
          </ul>
        )}
      </section>
    </AppShell>
  );
}
