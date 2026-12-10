from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

from core.config import settings
from models.signal import Signal
from services.phantom_fill import phantom_adjustment, summarize as summarize_phantom


# Односторонние 95%: та же граница, что у гейта плана по траекториям
# (services/tp_reachability.py, _Z95_ONE_SIDED).
_Z95_ONE_SIDED = 1.645


class ValidationGateService:
    """Profit-first paper/live-shadow validation gates for go-live readiness.

    (#validation-expectancy-2026-12-10) Деньги в live открывает только
    ДОКАЗАННОЕ ожидание: нижняя 95%-граница среднего R на сделку по окну выше
    нуля и средний R положителен в обеих половинах окна. Прежний гейт «сумма
    PnL окна > 0» — это монетка: на выгрузке 10.12 (1430 закрытых, окно 50)
    сумма была положительной в 22% окон при среднем −0.12R на сделку; все
    прежние гейты разом проходили в 73 окнах, и следующие 100 сделок после них
    дали в среднем −0.18R. Новый гейт на той же истории: при окне 50 — 45
    ложных открытий (следующие 100 сделок −0.18R), при окне 200 — ни одного.
    Чтобы пройти при окне 200, нужно ≈ +0.11R на сделку; система с настоящими
    +0.15R проходит отдельную проверку в 72% случаев (моделирование, разброс
    0.94R как в истории).

    positive_then_negative остаётся в отчёте, но не блокирует: это не мера
    прибыли. По той же истории его доля в окне 50 — медиана 42% (2–82%), ниже
    порога 25% в 10% окон независимо от результата, то есть он держал live
    закрытым и для системы с перевесом.
    """

    def __init__(
        self,
        *,
        min_closed: int | None = None,
        failed_setup_max_pct: float | None = None,
        positive_then_negative_max_pct: float | None = None,
        cohort_start: str | None = None,
    ):
        self.min_closed = int(min_closed or getattr(settings, "VALIDATION_MIN_CLOSED_SIGNALS", 300))
        # (#paradigm-2026-12-10) Когорта: в окно идут только сделки, созданные
        # с этой даты (UTC). Решение владельца 10.12: каскад — песочница, и
        # право на live он заслуживает новой когортой после смены логики, а не
        # историей, которую она уже не описывает. Пусто — без отсечки.
        self.cohort_start = self._parse_cohort(
            cohort_start if cohort_start is not None else getattr(settings, "VALIDATION_COHORT_START", ""))
        self.failed_setup_max_pct = float(
            failed_setup_max_pct if failed_setup_max_pct is not None else getattr(settings, "VALIDATION_FAILED_SETUP_MAX_PCT", 35.0)
        )
        self.positive_then_negative_max_pct = float(
            positive_then_negative_max_pct
            if positive_then_negative_max_pct is not None
            else getattr(settings, "VALIDATION_POSITIVE_THEN_NEGATIVE_MAX_PCT", 25.0)
        )

    # (#phantom-fill-2026-07-25) Детектор вынесен в services/phantom_fill.py —
    # один источник правды для validation-gates, /analytics/summary и отчётов.
    _phantom_adjustment = staticmethod(phantom_adjustment)

    @staticmethod
    def _parse_cohort(value) -> datetime | None:
        text = str(value or "").strip()
        if not text:
            return None
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)

    def evaluate(self, db: Session, limit: int | None = None) -> dict[str, Any]:
        sample_limit = max(int(limit or self.min_closed), self.min_closed)
        query = db.query(Signal).filter(Signal.status == "closed")
        if self.cohort_start is not None:
            query = query.filter(Signal.created_at >= self.cohort_start)
        signals = (
            query
            .order_by(Signal.id.desc())
            .limit(sample_limit)
            .all()
        )
        closed_count = len(signals)
        net_pnl = round(sum(float(signal.closed_net_pnl or 0.0) for signal in signals), 6)

        # (#phantom-fill-2026-07-25) Честный PnL: снимаем завышение фантомных филлов.
        phantom = summarize_phantom(signals)
        phantom_count = phantom["phantom_fill_count"]
        phantom_delta = phantom["phantom_fill_delta_usdt"]
        phantom_signal_ids = phantom["phantom_fill_signal_ids"]
        net_pnl_honest = round(net_pnl + phantom_delta, 6)

        expectancy = self._expectancy(signals)

        failed_setup_count = sum(1 for signal in signals if signal.closed_reason == "failed_setup_exit")
        failed_setup_share = round((failed_setup_count / closed_count * 100), 2) if closed_count else 0.0

        lifecycle_rows = []
        for signal in signals:
            lifecycle = (signal.plan_json or {}).get("lifecycle") or {}
            if lifecycle:
                lifecycle_rows.append(lifecycle)
        lifecycle_count = len(lifecycle_rows)
        positive_then_negative_count = sum(1 for row in lifecycle_rows if row.get("positive_then_negative"))
        positive_then_negative_rate = round((positive_then_negative_count / lifecycle_count * 100), 2) if lifecycle_count else 0.0

        gates = {
            # Гейт судит по ЧЕСТНОМУ PnL: фантомные филлы не должны открывать live.
            "rolling_net_pnl_positive": net_pnl_honest > 0,
            "expectancy_proven_positive": bool(expectancy["proven"]),
            "no_phantom_fills_in_sample": phantom_count == 0,
            "failed_setup_below_threshold": failed_setup_share < self.failed_setup_max_pct if closed_count else False,
            "positive_then_negative_below_threshold": (
                positive_then_negative_rate < self.positive_then_negative_max_pct if lifecycle_count else False
            ),
            "min_closed_outcomes": closed_count >= self.min_closed,
        }
        blockers: list[str] = []
        if not gates["rolling_net_pnl_positive"]:
            blockers.append("validation rolling net PnL is not positive after costs (honest fills)")
        if not gates["no_phantom_fills_in_sample"]:
            blockers.append(
                f"sample contains {phantom_count} phantom-fill outcomes (result_pct > mfe_pct): "
                "PnL is fiction until they roll out of the window"
            )
        if not gates["expectancy_proven_positive"]:
            blockers.append(
                "validation expectancy is not proven positive: lower 95% bound of mean R per trade "
                "must be above 0 and both halves of the window must have mean R above 0"
            )
        if not gates["failed_setup_below_threshold"]:
            blockers.append("validation failed_setup_exit share is above threshold")
        if not gates["min_closed_outcomes"]:
            cohort = (f" created since {self.cohort_start.date().isoformat()} (new cohort)"
                      if self.cohort_start is not None else "")
            blockers.append(f"validation requires at least {self.min_closed} closed paper/live_shadow outcomes{cohort}")

        return {
            "ready": not blockers,
            "blockers": blockers,
            "sample_limit": sample_limit,
            "closed_count": closed_count,
            "min_closed": self.min_closed,
            "cohort_start": self.cohort_start.isoformat() if self.cohort_start is not None else None,
            "net_pnl_usdt": net_pnl,
            "net_pnl_honest_usdt": net_pnl_honest,
            "phantom_fill_count": phantom_count,
            "phantom_fill_overstatement_usdt": round(abs(phantom_delta), 6),
            "phantom_fill_signal_ids": phantom_signal_ids,
            "failed_setup_count": failed_setup_count,
            "failed_setup_share_pct": failed_setup_share,
            "failed_setup_max_pct": self.failed_setup_max_pct,
            "lifecycle_count": lifecycle_count,
            "positive_then_negative_count": positive_then_negative_count,
            "positive_then_negative_rate_pct": positive_then_negative_rate,
            "positive_then_negative_max_pct": self.positive_then_negative_max_pct,
            "gates": gates,
            "expectancy": expectancy,
            # в отчёте, но не блокирует (#validation-expectancy-2026-12-10)
            "informational_gates": ["positive_then_negative_below_threshold"],
        }

    @classmethod
    def _expectancy(cls, signals: list) -> dict[str, Any]:
        """Средний R на сделку по окну, его нижняя 95%-граница и половины.

        R = честный net (с поправкой фантомного филла) / |net_pnl_stop|. Сделки
        без планового риска в расчёт не входят. Половины — по времени: старшая и
        младшая по id части окна.
        """
        rows: list[tuple[int, float]] = []
        for signal in signals:
            try:
                risk = abs(float(signal.net_pnl_stop or 0.0))
                net = float(signal.closed_net_pnl)
            except (TypeError, ValueError):
                continue
            if risk <= 0 or not math.isfinite(net):
                continue
            _, adj = cls._phantom_adjustment(signal)
            rows.append((int(signal.id or 0), (net + adj) / risk))
        rows.sort()
        values = [r for _, r in rows]
        n = len(values)
        out: dict[str, Any] = {"n": n, "mean_r": None, "se_r": None, "lower95_r": None,
                               "first_half_mean_r": None, "second_half_mean_r": None,
                               "z": _Z95_ONE_SIDED, "proven": False}
        if n < 2:
            return out
        mean = sum(values) / n
        var = sum((v - mean) ** 2 for v in values) / (n - 1)
        se = math.sqrt(var / n)
        half = n // 2
        first = sum(values[:half]) / half if half else None
        second = sum(values[half:]) / (n - half)
        lower = mean - _Z95_ONE_SIDED * se
        out.update({
            "mean_r": round(mean, 4), "se_r": round(se, 4), "lower95_r": round(lower, 4),
            "first_half_mean_r": None if first is None else round(first, 4),
            "second_half_mean_r": round(second, 4),
            "proven": bool(lower > 0 and first is not None and first > 0 and second > 0),
        })
        return out

    def live_blockers(self, db: Session, limit: int | None = None) -> dict[str, Any]:
        """Return validation readiness only when live trading is enabled.

        Paper mode can keep collecting data, but live/live_limited must not start
        or run while the profit gates fail.
        """
        state = self.evaluate(db, limit=limit)
        state["live_enabled"] = bool(settings.is_live_enabled)
        state["enforced"] = bool(settings.is_live_enabled)
        state["live_blockers"] = state.get("blockers", []) if settings.is_live_enabled else []
        return state
