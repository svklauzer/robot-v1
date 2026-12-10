from datetime import datetime, timezone, timedelta

from core.config import settings


class SignalQualityService:
    def grade(
        self,
        confidence: float,
        rationale: str,
        regime: str | None = None,
        setup_score: float | None = None,
        effective_confidence: float | None = None,
    ) -> str:
        score = float(effective_confidence if effective_confidence is not None else confidence or 0)

        rationale = str(rationale or "")
        regime = str(regime or "")

        if setup_score is not None:
            setup_score = float(setup_score)

            if setup_score >= 85:
                score += 4
            elif setup_score >= 75:
                score += 3
            elif setup_score >= 65:
                score += 2
            elif setup_score >= 55:
                score += 1
            elif setup_score < 45:
                score -= 3

        # (#grade-regime-bonus-2026-07-30) Надбавка +1 трендовым режимам УБРАНА.
        #
        # Она не выведена ни из какого измерения, а стоила денег: +1 двигает
        # пограничную сделку из B в A, а грейд управляет размером и плечом —
        # `_grade_mult` 0.5 → 1.0, `LEVERAGE_GRADE_B` 0.4 → `LEVERAGE_GRADE_A` 0.7.
        # То есть формула качества удваивала ставку тому классу входов, который
        # по замеру 30.07 единственный достоверно отрицателен:
        #
        #   trend_up_candidate × B: n=50, −0.247R, 95% ДИ [−0.429; −0.058],
        #   устойчиво на обеих половинах выборки (H1 −0.250, H2 −0.239).
        #
        # Сам грейд при этом исходы не различает вовсе: A +0.090R [−0.210; +0.434],
        # B −0.070R [−0.181; +0.048] — оба интервала накрывают ноль. Чтобы
        # отличить A от нуля, нужно ~1500 сделок, есть 50. Раз ось не предсказывает
        # результат, надбавки внутри неё тем более не должны раздавать размер.
        #
        # Штраф mixed/flat оставлен: он режет размер там, где структуры нет, —
        # ошибка в консервативную сторону.
        if regime in ["mixed", "flat"]:
            score -= 1

        if "approved_weak_volume" in rationale or "weak_volume" in rationale:
            score -= 1

        # (#grade-fix-2026-07-06) Пороги — из settings (были захардкожены 88/78/62).
        if score >= float(getattr(settings, "GRADE_A_PLUS_MIN_SCORE", 82.0)):
            return "A+"

        if score >= float(getattr(settings, "GRADE_A_MIN_SCORE", 73.0)):
            return "A"

        if score >= float(getattr(settings, "GRADE_B_MIN_SCORE", 62.0)):
            return "B"

        return "C"

    def should_publish_to_clients(
        self,
        grade: str,
        setup_score: float | None = None,
        effective_confidence: float | None = None,
        setup_decision: str | None = None,
        setup_quality: dict | None = None,
    ) -> bool:
        if setup_decision != "approve":
            return False

        if setup_score is None or effective_confidence is None:
            return False

        setup_score = float(setup_score)
        effective_confidence = float(effective_confidence)
        setup_quality = setup_quality or {}

        weak_volume_count = int(setup_quality.get("weak_volume_count") or 0)
        trend_alignment = float(setup_quality.get("trend_alignment") or 0.0)
        entry_timing = float(setup_quality.get("entry_timing") or 0.0)
        volume_confirmation = float(setup_quality.get("volume_confirmation") or 0.0)

        weak_volume_max_count = int(getattr(settings, "PUBLISH_WEAK_VOLUME_MAX_COUNT", 4))
        weak_volume_min_confirmation = float(getattr(settings, "PUBLISH_WEAK_VOLUME_MIN_CONFIRMATION", 3.0))
        min_trend_alignment = float(getattr(settings, "PUBLISH_MIN_TREND_ALIGNMENT", 30.0))
        min_entry_timing = float(getattr(settings, "PUBLISH_MIN_ENTRY_TIMING", 12.0))

        # Execution gates for publish path (configurable).
        # Слабый объём + низкое подтверждение = не публикуем даже в paper.
        if weak_volume_count >= weak_volume_max_count and volume_confirmation <= weak_volume_min_confirmation:
            return False
        if trend_alignment < min_trend_alignment:
            return False
        if entry_timing < min_entry_timing:
            return False

        # (#paper-live-parity-entry-2026-12-10) Один набор порогов во всех
        # режимах исполнения. Раньше режим выбирал разные системы: в paper —
        # A+/A/B при setup ≥ 60/62/58 и confidence ≥ 60; в live/live_limited
        # (ровно те значения, которых требует live_preflight) — только A+/A при
        # setup ≥ 70 и confidence ≥ 68, грейд B не торговался вовсе;
        # live_signal/live_trade — ещё строже. Решение о переходе в live
        # принималось бы по цифрам одной системы, а торговала бы другая.
        #
        # Выгрузка 10.12, тренд и разворот с 05.09 (есть setup_score), n=772:
        # правила live (этот фильтр + live-пороги PROD_GATE) пропустили бы 127
        # сделок (16.5%), все 397 сделок грейда B отсекались бы здесь.
        # Пропущенные: −0.027R [−0.217; +0.163], отсечённые: −0.074R [−0.143;
        # −0.006]; по половинам −0.018 против −0.136 и −0.041 против −0.017 —
        # знак разницы меняется, отбор не доказан. Сами оси исходы не различают:
        # Спирмен с R у confidence −0.01, у setup_score 0.00 (n=1036 и 759);
        # грейд B против A при равных месяце и движке +0.10R [−0.01; +0.21],
        # обе половины положительны. Строже под live — только по замеру вперёд.
        if grade == "A+":
            return setup_score >= 60 and effective_confidence >= 60

        if grade == "A":
            return setup_score >= 62 and effective_confidence >= 60

        if grade == "B":
            return setup_score >= 58 and effective_confidence >= 60

        # Grade C не публикуется — не загрязняем статистику слабыми сетапами.
        return False

    def expiry_time(self, grade: str):
        now = datetime.now(timezone.utc)

        if grade == "A+":
            return now + timedelta(minutes=90)

        if grade == "A":
            return now + timedelta(minutes=60)

        if grade == "B":
            return now + timedelta(minutes=45)

        return now + timedelta(minutes=30)

    def human_risk_label(self, grade: str) -> str:
        if grade == "A+":
            return "низкий/средний"

        if grade == "A":
            return "средний"

        if grade == "B":
            return "повышенный"

        return "обучающий/dev"
