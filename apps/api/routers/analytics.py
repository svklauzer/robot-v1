"""Аналитика (#bury-cascade-2026-12-28): только проверки и подбор Дончиана.

Эндпоинты внутридневного каскада, ML, сетки и арбитража удалены вместе с
этими контурами (вердикт 28.12: перевеса нет ни у одного движка). Расчёты
идут в фоне: первый запрос запускает, следующие возвращают статус или итог.
"""
from fastapi import APIRouter, Depends

from core.security import require_owner_action

router = APIRouter(prefix="/analytics", tags=["analytics"])


@router.get("/htf-trend-test", dependencies=[Depends(require_owner_action)])
def analytics_htf_trend_test(days: float = 3000.0, refresh: bool = False):
    """(#htf-trend-test-2026-12-07) Тренд на старших таймфреймах: пробой
    канала Дончиана (1d) и пересечение EMA (4h) — правило задано заранее,
    стоп 2 ATR, выход по каналу/пересечению или трейл 3 ATR, издержки и funding;
    контроль — случайный вход той же стороны. В фоне; повторяй до status=done.
    Ничего не включает. (Режим mode=trades — сделки каскада против старшего
    режима — удалён вместе с каскадом 28.12.)"""
    from services import htf_trend_test

    return htf_trend_test.start_or_get(days=min(max(days, 365.0), 4000.0), refresh=refresh)


@router.get("/donchian-portfolio", dependencies=[Depends(require_owner_action)])
def analytics_donchian_portfolio(days: float = 3000.0, refresh: bool = False):
    """(#donchian-portfolio-2026-12-07) Портфельная симуляция Дончиана 20/10 на
    дневках: один счёт, все символы, риск на сделку 0.25–2 %, лимит риска на
    направление, плечо до 10, издержки и funding. CAGR, просадка, годы,
    половины. В фоне; опрашивать без refresh. Ничего не включает."""
    from services import donchian_portfolio

    return donchian_portfolio.start_or_get(days=min(max(days, 365.0), 4000.0), refresh=refresh)


@router.get("/donchian-filters", dependencies=[Depends(require_owner_action)])
def analytics_donchian_filters(days: float = 3000.0, refresh: bool = False):
    """(#donchian-filters-2026-12-07) Фильтры боковика для Дончиана 20/10
    (SMA200, ADX≥20, объём выше среднего): отсечённые сделки против
    оставленных по половинам и портфель с фильтром против без. В фоне;
    опрашивать без refresh. Ничего не включает."""
    from services import donchian_filters

    return donchian_filters.start_or_get(days=min(max(days, 365.0), 4000.0), refresh=refresh)

@router.get("/donchian-universe", dependencies=[Depends(require_owner_action)])
def analytics_donchian_universe(days: float = 3000.0, refresh: bool = False):
    """(#donchian-universe-2026-12-08) Дончиан 20/10 на 20 символах вне
    исходных 15 (DONCHIAN_EXTRA_SYMBOLS): правило − контроль по половинам,
    доля символов в плюсе, соседи; вердикт accept/reject/insufficient по
    правилу, заданному заранее. В фоне; опрашивать без refresh. Ничего не
    включает."""
    from services import donchian_universe

    return donchian_universe.start_or_get(days=min(max(days, 365.0), 4000.0), refresh=refresh)


@router.get("/donchian-tf-test", dependencies=[Depends(require_owner_action)])
def analytics_donchian_tf_test(tf: str = "1d", refresh: bool = False, compact: bool = False):
    """(#donchian-universal-2026-12-10) Дончиан 20/10 на таймфрейме tf (1w, 1d,
    4h, 1h, 15m, 5m) с вариантами из таблицы владельца: вердикт по правилу
    donchian_universe отдельно на группу base/ext и вариант. Вердикт пишется
    в книгу таймфрейма — по нему решается, какие ячейки могут идти в live.
    (#donchian-exits-2026-12-11) Ячейки фиксации прибыли (tp2r, half1r_be,
    chandelier3) и входа без закрытия (intrabar). compact=true — только
    сводная таблица. В фоне; опрашивать без refresh (refresh=true — пересчитать)."""
    from services import donchian_tf_test

    return donchian_tf_test.start_or_get(str(tf or "").strip().lower(), refresh=refresh, compact=compact)


@router.get("/donchian-wfo", dependencies=[Depends(require_owner_action)])
def analytics_donchian_wfo(tf: str = "1d", refresh: bool = False, compact: bool = False):
    """(#donchian-wfo-2026-12-16) Подбор настроек Дончиана под таймфрейм tf
    (1w, 1d, 4h, 1h, 15m, 5m): сетка канал × выход (канал или ступенчатый
    трейлинг с безубытком) × EMA/ADX/Choppiness, лонг и шорт раздельно,
    walk-forward по 4 фолдам — настройки для фолда выбираются только по
    прошлым сделкам, вердикт (donchian_universe, пороги по ТФ) — по сделкам вне
    выборки против случайного входа (несколько входов на сделку). Опорные
    клетки — правило 07.12 и правило из видео 16.12. Итог пишется в книгу
    таймфрейма; книга торгует выбором стороны, если tf в DONCHIAN_WFO_APPLY
    (выше бумаги — только при accept стороны). compact=true — сводная таблица и
    фолды. В фоне; опрашивать без refresh."""
    from services import donchian_wfo

    return donchian_wfo.start_or_get(str(tf or "").strip().lower(), refresh=refresh, compact=compact)


@router.get("/donchian-probe", dependencies=[Depends(require_owner_action)])
def analytics_donchian_probe(tf: str = "15m", side: str = "long", cells: str = "", preset: str = "",
                             refresh: bool = False, compact: bool = False):
    """(#donchian-probe-2026-12-17) Проба фиксированных клеток Дончиана: та же
    механика и тот же контроль, что у опорных клеток подбора (вся история, на
    сделку несколько случайных входов той же стороны с теми же выходами),
    вердикт donchian_universe с порогами ТФ — и разбор: R до издержек,
    издержки, причины выхода, сколько сделок дошло до +0.5R/+1R/+2R. Без
    cells — набор be05, заданный до замера (запрос владельца 17.12: лонги
    M15/M5 с безубытком на +0.5R). side: long | short | both. В книги не
    пишется. compact=true — сводная таблица. В фоне; опрашивать без refresh."""
    from services import donchian_probe

    return donchian_probe.start_or_get(tf, cells=cells, preset=preset, side=side, refresh=refresh,
                                       compact=compact)


@router.get("/donchian-risk-sim", dependencies=[Depends(require_owner_action)])
def analytics_donchian_risk_sim(tf: str = "4h", refresh: bool = False):
    """(#donchian-risk-sim-2026-12-17) Риск книги Дончиана по таймфрейму:
    сделки вне выборки сторон, получивших accept подбора, — через один счёт
    книги (риск × капитал, лимит плеча DONCHIAN_MAX_LEVERAGE, одна позиция на
    символ, переоценка в полночь) на сетке риска 0.2–1%; блочный бутстреп
    годовой просадки (2000 траекторий, блоки 7 дней у H1/H4, 30 у D1);
    рекомендованный риск — наибольший с p95 ≤ 35% и p99 ≤ 50%. Риск книг не
    меняет (ключ DONCHIAN_RISK_BY_TF ставится коммитом). В фоне; опрашивать
    без refresh."""
    from services import donchian_risk_sim

    return donchian_risk_sim.start_or_get(tf, refresh=refresh)


@router.get("/donchian-coins", dependencies=[Depends(require_owner_action)])
def analytics_donchian_coins(tf: str = "1d", refresh: bool = False):
    """(#donchian-coins-2026-12-28) Ревизия монет Дончиана по всей истории ТФ:
    клетка, которой книга торгует сейчас (по группе и стороне), по каждой монете
    против случайного входа в том же фолде; категории stable_plus / stable_minus
    / mixed / few по половинам; проверка вперёд — помогает ли исключение монет,
    отобранных только по прошлым фолдам (правила A и B), против исключения
    наугад. Плюс сделки самой книги по монетам. Фоновый расчёт: первый запрос
    запускает, следующие возвращают статус или итог. Торговлю не меняет."""
    from services import donchian_coins

    return donchian_coins.start_or_get(tf, refresh=refresh)


@router.get("/xs-momentum", dependencies=[Depends(require_owner_action)])
def analytics_xs_momentum(refresh: bool = False):
    """(#xs-momentum-2026-12-28) Кросс-секционный моментум на дневках OKX по
    всем символам книг Дончиана: лонг верхней трети по доходности за L дней,
    шорт нижней, нейтрально по долларам, семь перекрывающихся недельных
    портфелей; издержки и funding; контроль — ранжирование по случайным
    блужданиям с той же инерцией ног; соседи L и walk-forward. Правило и
    вердикт заданы в модуле до прогона. Фоновый расчёт: первый запрос
    запускает, следующие возвращают статус или итог. Торговлю не меняет."""
    from services import xs_momentum

    return xs_momentum.start_or_get(refresh=refresh)
