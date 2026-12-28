"use client";

/* (#ui-cleanup-2026-07-28) Навигация группами: то, на что смотрят каждый день,
   и то, что открывают редко.

   (#bury-cascade-2026-12-28) Внутридневной каскад, ML, сетка и арбитраж
   удалены (перевеса нет ни у одного движка) — вместе с их страницами: сигналы,
   позиции, решения, аналитика каскада, бэктест, стакан, ML, Grid, Funding Arb,
   Venues. Торговое ядро — книги Дончиана. */

import Link from "next/link";
import { usePathname } from "next/navigation";

type Item = { href: string; label: string };

const GROUPS: { title: string; items: Item[] }[] = [
  {
    title: "Торговля",
    items: [
      { href: "/", label: "Обзор" },
      { href: "/donchian", label: "Дончиан" },
    ],
  },
  {
    title: "Система",
    items: [
      { href: "/health", label: "Здоровье" },
      // Только чтение: что действует и откуда взято (env против дефолта кода).
      { href: "/config", label: "Конфигурация" },
    ],
  },
  {
    title: "Продукт",
    items: [
      { href: "/clients", label: "Клиенты" },
      { href: "/payments", label: "Платежи" },
      { href: "/reports", label: "Отчёты" },
    ],
  },
];

export default function Nav() {
  const pathname = usePathname();

  return (
    <nav className="sticky top-4 z-20 rounded-3xl border border-emerald-800/70 bg-slate-950/80 p-3 shadow-2xl shadow-emerald-950/30 backdrop-blur">
      <div className="flex flex-col gap-2">
        {GROUPS.map((group) => (
          <div key={group.title} className="flex flex-wrap items-center gap-2">
            <span className="w-20 shrink-0 text-xs font-semibold uppercase tracking-wide text-emerald-100/35">
              {group.title}
            </span>
            {group.items.map((item) => {
              const active =
                item.href === "/" ? pathname === "/" : pathname.startsWith(item.href);

              const base = "shrink-0 whitespace-nowrap rounded-2xl px-3.5 py-1.5 text-sm transition";
              const cls = active
                ? `${base} bg-emerald-400 font-bold text-slate-950 shadow-lg shadow-emerald-900/30`
                : `${base} font-semibold text-emerald-100/75 hover:bg-emerald-900/60 hover:text-emerald-50`;

              return (
                <Link key={item.href} href={item.href} className={cls}>
                  {item.label}
                </Link>
              );
            })}
          </div>
        ))}
      </div>
    </nav>
  );
}
