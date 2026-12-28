from pydantic_settings import BaseSettings, SettingsConfigDict
from typing import List

# (#mode-typo-2026-09-05) Допустимые значения строковых режимов. Список живёт
# рядом с проверкой в production_blockers(): гейт, сравнивающий режим строкой,
# без него разоружается опечаткой молча.
_MODE_CHOICES: dict[str, frozenset[str]] = {
    # (#donchian-live-2026-12-10) опечатка в режиме исполнения Дончиана или в
    # режиме маржи — блокер, а не молчаливая подмена
    "DONCHIAN_EXECUTION_MODE": frozenset({"paper", "dry_run", "live"}),
    "DONCHIAN_MARGIN_MODE": frozenset({"isolated", "cross"}),
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # =========================
    # APP
    # =========================
    APP_ENV: str = "development"
    JWT_SECRET: str = "dev-jwt-secret-change-me"
    NEXT_PUBLIC_API_URL: str = "http://localhost:8000"
    # Доп. origins для CORS (прод-домен дашборда), через запятую.
    # localhost:3000 всегда разрешён (см. property cors_origins).
    CORS_ORIGINS: str = ""

    OWNER_EMAIL: str = "owner@example.com"
    OWNER_PASSWORD: str = "owner-password-change-me"
    OWNER_API_TOKEN: str = ""

    # =========================
    # DATABASE
    # =========================
    POSTGRES_DB: str = "robot"
    POSTGRES_USER: str = "robot"
    POSTGRES_PASSWORD: str = "robot"
    POSTGRES_HOST: str = "localhost"
    POSTGRES_PORT: int = 5432
    # Optional full connection string. When set (e.g. Render's Internal
    # Database URL), it overrides the split POSTGRES_* values above.
    DATABASE_URL: str = ""
    DB_AUTO_CREATE_SCHEMA: bool = True

    # =========================
    # HTX API
    # =========================
    HTX_API_KEY: str = ""
    HTX_API_SECRET: str = ""
    # Переопределение хоста HTX API. Для клиентов в AWS HTX рекомендует
    # api-aws.huobi.pro (ниже задержка, сервера HTX в AWS Tokyo). Пусто = дефолт ccxt.
    HTX_API_HOSTNAME: str = ""
    # ── Отказоустойчивость HTX (#htx-outage-2026-07-26) ───────────────────────
    # Инцидент 26.07: RequestTimeout на ПУБЛИЧНОМ /v1/common/timestamp (ключи ни
    # при чём — эндпоинт без авторизации). Сеть до api.huobi.pro из ДЦ Render
    # перестала отвечать. У HTX действительно несколько эндпоинтов, и идёт
    # миграция huobi.pro → htx.com, поэтому держим список запасных: при
    # размыкании цепи клиент сам переходит на следующий хост.
    HTX_API_HOSTNAME_FALLBACKS: str = "api.huobi.pro,api-aws.huobi.pro,api.htx.com"
    # Таймаут одного HTTP-вызова. Был 45с — это потолок заморозки на попытку.
    HTX_HTTP_TIMEOUT_MS: int = 15000
    # Размыкатель: после скольких подряд неудач считаем биржу недоступной и на
    # сколько секунд перестаём её дёргать (вместо 245с блокировки на вызов).
    # 2, а не 3: третий заход стоит ещё 15с заморозки, а информации не добавляет —
    # если два вызова подряд не прошли, биржа недоступна. Цена ложного срабатывания
    # (разовый сбой) — 120с без торговли; цена медленного размыкания — убитый инстанс.
    HTX_CIRCUIT_FAILURE_THRESHOLD: int = 2
    HTX_CIRCUIT_OPEN_SECONDS: float = 120.0

    # =========================
    # OKX API (#okx-satellite-2026-09-02)
    # =========================
    # OKX — ручной сателлит HTX: ACTIVE_EXCHANGE переключает, какую биржу
    # конструируют существующие сервисы (см. services/exchange_factory.py).
    # Обе биржи НИКОГДА не торгуют одновременно — переключение только руками
    # (Render env + редеплой), автофейловера нет. См. план #okx-satellite.
    OKX_API_KEY: str = ""
    OKX_API_SECRET: str = ""
    # OKX-специфика: третий креденшл, задаётся при создании API-ключа на бирже.
    # У HTX/Kraken этого поля нет вовсе.
    OKX_API_PASSPHRASE: str = ""
    OKX_API_HOSTNAME: str = ""
    # Пусто по умолчанию: у OKX нет задокументированной истории многохостовой
    # миграции, как у HTX (#htx-outage-2026-07-26) — не гадаем заранее, заполним,
    # если реальная проблема с доступностью это покажет.
    OKX_API_HOSTNAME_FALLBACKS: str = ""
    OKX_HTTP_TIMEOUT_MS: int = 15000
    OKX_CIRCUIT_FAILURE_THRESHOLD: int = 2
    OKX_CIRCUIT_OPEN_SECONDS: float = 120.0
    OKX_MARKET_TYPE: str = "spot"
    OKX_PROXY_URL: str = ""
    # Единственная точка переключения активной биржи. "htx" сохраняет текущее
    # поведение без единого изменения конфига — переключение на "okx" требует
    # явного действия владельца.
    ACTIVE_EXCHANGE: str = "okx"

    # ── Предохранитель исходящей сети (#egress-guard-2026-07-26) ──────────────
    # Второй раунд логов 26.07: 65с между попытками при таймауте ccxt 15с — время
    # уходит в getaddrinfo, который синхронный и НЕ подчиняется таймауту ccxt.
    # Отсюда 5.5 минут блокировки на load_markets и «No open HTTP ports detected»:
    # порт слушается, но accept() не выполняется — сервис не поднялся вообще.
    # Резолвим в отдельном потоке с жёстким таймаутом: зависший поток бросаем.
    EGRESS_GUARD_ENABLED: bool = True
    EGRESS_DNS_TIMEOUT_SEC: float = 3.0
    EGRESS_CACHE_TTL_SEC: float = 30.0
    # ── Монитор исходящей сети (#egress-monitor-2026-07-26) ───────────────────
    # Статус-страница Render показывает «All Systems Operational» и «No downtime»
    # за 26.07, тогда как инстанс в те же часы не видел ни HTX, ни Kraken.
    # Противоречия нет: глобальная страница отражает платформенные сервисы, а не
    # egress конкретного инстанса. Доказательства собираем сами, с той стороны,
    # где проблема, — вместе с контрольной группой хостов для разделения причин.
    EGRESS_MONITOR_ENABLED: bool = True
    EGRESS_MONITOR_INTERVAL_SEC: int = 60
    EGRESS_MONITOR_TIMEOUT_SEC: float = 5.0
    EGRESS_MONITOR_PATH: str = "storage/ml/egress_monitor.jsonl"

    HTX_MARKET_TYPE: str = "spot"
    # Универсум подобран по РЕАЛЬНОЙ ликвидности HTX spot (top-of-book спред):
    # BTC ~0.00002%, ETH ~0.0006%, AVAX ~0.008%, XRP ~0.017%, SOL ~0.036%,
    # TRX ~0.089% (HTX-native, глубокий). DOT убран — спред 0.2–1%+ (хронический
    # неликвид). ADA убран по ЖИВОЙ телеметрии: спред 0.14–0.61% (а не ~0.017%,
    # как считалось) — постоянно бьёт depth-гейт (0.12%), заваливал ленту blocked,
    # а когда проскакивал — слив на спреде (#95 -5.05, #85 -3.85). LINK/LTC/DOGE/BNB
    # НЕ добавлены — их spot спред (0.12–1%) тоже хуже порога.
    # (#illiquid-2026-07-27) Вселенная без ARB. Замер спреда против типичного хода
    # (медиана MFE тренда 0.49%) даёт разрыв на порядок:
    #   BTC 0.0000%  ETH 0.0005%  XRP 0.0009%  TRX 0.0024%  SOL 0.0094%
    #   AVAX 0.0175%  ADA 0.0178%          ← все ниже 4% от хода
    #   ARB  0.3652%  (макс 0.365%)        ← 74.5% хода уходит в спред
    # ARB дважды блокировался `depth_spread_too_wide` 27.07 и ранее был
    # дисквалифицирован из cross-arb как «шум тонкой пары» (19.07).
    # Исторические +6.28 USDT по нему — три сделки, из них одна CRT с MFE 9.16%:
    # выброс на малой выборке, а не доказанный edge.
    # NB: боевая вселенная задаётся HTX_SYMBOLS в env Render — там ARB тоже
    # нужно убрать, иначе дефолт не применится.
    HTX_SYMBOLS: str = "BTC/USDT,ETH/USDT,SOL/USDT,XRP/USDT,DOGE/USDT,HYPE/USDT,LINK/USDT,LTC/USDT,BCH/USDT,ZEC/USDT,ADA/USDT,DOT/USDT,AVAX/USDT"
    # (#okx-universe-2026-09-12) Вселенная OKX. У каждой биржи свой листинг и
    # своя ликвидность: на OKX есть то, чего нет на HTX, и наоборот. Вселенная
    # следует за биржей ИСПОЛНЕНИЯ (ACTIVE_EXCHANGE) — переключение биржи само
    # переключает список. Пусто — берётся HTX_SYMBOLS, как было до ключа.
    # Список выбран владельцем 12.09 (research.okx_universe): CHIP и PI —
    # эксперимент, их нет на HTX.
    OKX_SYMBOLS: str = "BTC/USDT,ETH/USDT,SOL/USDT,XRP/USDT,DOGE/USDT,HYPE/USDT,LINK/USDT,LTC/USDT,CHIP/USDT,PI/USDT,BCH/USDT,ZEC/USDT,ADA/USDT,DOT/USDT,AVAX/USDT"
    ALLOW_MARKET_MOCK: bool = False
    # Proxy for HTX/Huobi API (optional). Same format as TELEGRAM_PROXY_URL.
    HTX_PROXY_URL: str = ""

    # =========================
    # TELEGRAM
    # =========================
    TELEGRAM_BOT_TOKEN: str = ""
    # Username бота без @ (например finmt_bot) — для deep-link в FREE-тизере.
    TELEGRAM_BOT_USERNAME: str = ""
    TELEGRAM_OWNER_CHAT_ID: int = 0
    TELEGRAM_FREE_SIGNALS_CHAT_ID: int = 0
    TELEGRAM_VIP_SIGNALS_CHAT_ID: int = 0

    # Proxy for Telegram API (optional).
    # Set to socks5://user:pass@host:port or http://user:pass@host:port
    # if the server cannot reach api.telegram.org directly.
    TELEGRAM_PROXY_URL: str = ""
    # Separate connect timeout to detect network-level blocks quickly.
    TELEGRAM_CONNECT_TIMEOUT: float = 15.0
    TELEGRAM_READ_TIMEOUT: float = 30.0

    # Общий секрет вебхука. Передаётся в setWebhook(secret_token=...), Telegram
    # шлёт его обратно заголовком X-Telegram-Bot-Api-Secret-Token. Без него
    # POST /telegram/webhook принимает запрос от кого угодно, а через него
    # проходит подтверждение оплаты — то есть подписку можно активировать
    # одним curl. Пусто → в production денежные апдейты отклоняются.
    TELEGRAM_WEBHOOK_SECRET: str = ""

    # Публичный адрес самого API. Нужен, чтобы зарегистрировать вебхук на себя.
    # NEXT_PUBLIC_API_URL для этого не годится: на robot-api он не задан и
    # по дефолту равен localhost — вебхук ушёл бы в никуда.
    PUBLIC_API_URL: str = ""

    # Капитал по умолчанию: стартовый капитал бумажных книг Дончиана (при
    # DONCHIAN_START_EQUITY_USDT = 0), база дневного лимита live_safety и запасной
    # капитал исполнителя, когда баланс биржи не прочитан.
    RISK_EQUITY_USDT: float = 300.0

    # =========================
    # ROBOT
    # =========================
    ROBOT_MODE: str = "paper"

    # =========================
    # TRADE ENGINE
    # =========================
    TRADING_MODE: str = "paper_trade" # 24.11: синхрон с render
    MARKET_TYPE: str = "spot"
    ENABLE_LIVE_ORDERS: bool = False

    # ── LiveExecutor: безопасное ядро исполнения (готовность к Live) ──────────
    # Режим живого пути: off | dry_run | live. dry_run по умолчанию — живая логика
    # проходит ПОЛНОСТЬЮ, но реальный ордер НЕ отправляется (валидация на бумаге).
    # live разрешён ТОЛЬКО при ENABLE_LIVE_ORDERS=true (иначе понижается до dry_run).
    LIVE_EXECUTION_MODE: str = "dry_run"
    LIVE_SET_LEVERAGE: bool = True            # выставлять плечо/режим маржи для swap
    LIVE_MARGIN_MODE: str = "cross"           # cross | isolated (swap)
    LIVE_FILL_POLL_TIMEOUT_SEC: float = 10.0  # ждать подтверждения филла
    LIVE_FILL_POLL_INTERVAL_SEC: float = 1.0
    # Предохранитель: макс. нотионал ОДНОГО ордера АБСОЛЮТНОЙ СУММОЙ. 0 → выкл.
    # (#no-static-position-size-2026-09-20) ВЫКЛЮЧЕН. Держался на 250 и всё это
    # время оставался настоящим потолком размера позиции: при эквити 3000 он
    # резал сделку до 250 там, где маржевый лимит разрешал 390. Сумма не растёт
    # ни со счётом, ни с плечом — на 30 000 она держала бы тот же размер, что и
    # на 300, то есть ровно то поведение, против которого владелец возражал
    # раз за разом. Заменён долей ниже. Оставлен в коде как аварийный
    # предохранитель для конфигураций, где капитал неизвестен, а не как
    # рабочая настройка: включать обратно значит снова закрепить размер.
    LIVE_MAX_ORDER_NOTIONAL_USDT: float = 0.0
    # (#sizing-scales-with-equity-2026-09-19) Тот же потолок, но ДОЛЕЙ от
    # экспозиции (капитал × плечо) — и теперь это ЕДИНСТВЕННЫЙ действующий.
    # Растёт со счётом и с плечом сам, правок конфига при пополнении не требует.
    # Размер сделки задаёт риск на сделку; доля здесь — предохранитель от узкого
    # стопа, а не регулятор размера.
    LIVE_MAX_ORDER_NOTIONAL_PCT: float = 20.0
    # Сайзинг от РЕАЛЬНОГО баланса биржи (fetch_balance), а не от RISK_EQUITY_USDT.
    # В live эквити = свободный USDT соответствующего счёта в моменте (SPOT и
    # USDT-M фьючерсы — РАЗНЫЕ счета HTX). Растёт с пополнениями владельца и
    # прибылью. RISK_EQUITY_USDT остаётся дефолтом для paper/dry_run и fallback.
    LIVE_SIZE_FROM_BALANCE: bool = True
    LIVE_BALANCE_CACHE_SEC: float = 30.0      # TTL кэша баланса (не дёргать API на каждый сайзинг)
    LIVE_EXCHANGE_STOP_BUFFER_PCT: float = 0.5

    # ── Потолок плеча ────────────────────────────────────────────────────────
    # Жёсткий потолок: ни одна позиция не получит плечо выше (предохранитель).
    LIVE_MAX_LEVERAGE: float = 100.0

    # ── Режим маржи исполнителя по умолчанию (cross/isolated) ────────────────
    # isolated: риск каждой ставки локализован — одна сделка не каскадит на
    # другие, максимальный убыток предсказуем. Дончиан задаёт свой режим явно
    # (DONCHIAN_MARGIN_MODE); имя ключа историческое (направленный контур).
    TREND_MARGIN_MODE: str = "isolated"

    ENABLE_FUTURES: bool = True # 24.11: синхрон с render
    FUTURES_LEVERAGE: int = 100

    # (#memory-probe-2026-09-16) Строка memory_usage в лог; WARNING от доли
    # лимита контейнера.
    MEMORY_LOG_INTERVAL_SEC: float = 600.0
    MEMORY_WARN_SHARE: float = 0.85
    # Потолок журнала egress-монитора на постоянном диске: строка раз в минуту с
    # 26.07, Render диск не чистит. При превышении остаётся хвост в половину.
    EGRESS_MONITOR_MAX_BYTES: int = 20 * 1024 * 1024

    # (#market-data-swap-2026-10-25) Рынок, с которого берутся СВЕЧИ и ТИКЕР
    # (MarketDataService): индикаторы, цена входа и paper-выходы. Исполнение,
    # стакан и стопы идут по своп-контрактам, а символ BTC/USDT в ccxt — это СПОТ,
    # поэтому сигналы считались по одному инструменту, а торговались по другому.
    # spot — прежнее поведение (дефолт, ничего не меняет); swap — BTC/USDT →
    # BTC/USDT:USDT. Только для OKX; символ без свопа откатывается на спот с
    # предупреждением в логе. Любое другое значение читается как spot.
    MARKET_DATA_TYPE: str = "swap" # 24.11: синхрон с render

    # =========================
    # FUTURES EXECUTION
    # =========================
    # Рынок исполнения по умолчанию — своп (шорты и плечо); см. execution_market_type.
    ENABLE_FUTURES_EXECUTION: bool = True # 24.11: синхрон с render

    # =========================
    # RISK MANAGEMENT
    # =========================
    # Дневной лимит убытка live_safety (стоп-кран новых входов). Значение —
    # профиль бумажного исследования (владелец 27.11: бумага не должна вставать
    # после нескольких стопов, иначе пропадают данные).
    MAX_DAILY_LOSS_PCT: float = 40.0
    # (#max-trades-per-day-2026-07-25) Общий предохранитель активности. Дневной
    # лимит УБЫТКА не ловит чурн: серия мелких «безубытков» и перезаходов не
    # пробивает −3%, но выедает депозит комиссиями (round-trip 0.15% на сделку).
    # 0 = выключено. 12 ≈ верхняя граница нормального дня по телеметрии
    # (медиана 4–8 открытий/сутки, максимум 23 в аномальный день 25.06).
    #
    # (#kill-losers-2026-07-28) 12 → 3. Замер на 287 закрытых расставил всё по
    # местам: валовое ожидание +0.141 USDT на сделку, издержки — 0.495. Система
    # УГАДЫВАЕТ направление в плюс и платит за это втрое больше, чем берёт.
    # 287 сделок за 46 дней = 43 в неделю; у эталонного копи-трейдера с тем же
    # win-rate (65%) — 12.9. При том же наборе сделок втрое реже издержки падают
    # со 142 до ~47 USDT, и результат выходит к нулю ещё до любых улучшений
    # качества входа. Лимит 12 не связывал никогда (фактически 6.2/сутки) —
    # то есть предохранителя не было вовсе. - что ЗА БРЕД??? никто нормальный не ограничивает кол-во сделок??
    # ограничивать нужно кол-во убыточных сделок и не допускать убыточные сделки!! 
    MAX_TRADES_PER_DAY: int = 100

    # =========================
    # ДОНЧИАН 20/10 НА ДНЕВКАХ — бумажный движок (#donchian-engine-2026-12-07)
    # =========================
    # Первый вход с проверенным перевесом: 6.5 лет, 15 символов, правило минус
    # случайный вход +0.52R / +0.45R по половинам, портфель при риске 2 % —
    # ~90 %/год при просадке −77 % (бэктест; живая просадка обычно глубже).
    # Фильтры боковика (SMA200, ADX≥20, объём) отвергнуты 07.12: отсекали
    # лучшие сделки. Отдельная бумажная книга (services/donchian_engine.py),
    # реальных ордеров нет. Риск 2 % и обе стороны — решение владельца 07.12.
    DONCHIAN_ENABLED: bool = True
    DONCHIAN_AUTO_START: bool = True           # дефолт рантайм-флага при первом старте
    DONCHIAN_SYMBOLS: str = ""                 # пусто — OKX_SYMBOLS
    # (#donchian-universe-2026-12-08) Расширение вселенной — решение владельца
    # 08.12: ограничение числа символов искусственно, правило универсально.
    # Список задан заранее (20 ликвидных свопов OKX вне исходных 15), до замера.
    # Движок торгует их на бумаге отдельной группой «ext»: итог группы
    # считается отдельно, а тест /analytics/donchian-universe меряет то же
    # правило на их истории с заранее заданным вердиктом.
    DONCHIAN_EXTRA_SYMBOLS: str = ("BNB/USDT,TRX/USDT,SUI/USDT,TON/USDT,NEAR/USDT,APT/USDT,ARB/USDT,"
                                   "OP/USDT,ATOM/USDT,FIL/USDT,INJ/USDT,UNI/USDT,AAVE/USDT,ETC/USDT,"
                                   "XLM/USDT,HBAR/USDT,ICP/USDT,TAO/USDT,WLD/USDT,ENA/USDT")
    DONCHIAN_SIDES: str = "long,short"
    DONCHIAN_ENTRY_N: int = 20                 # пробой канала N дней
    DONCHIAN_EXIT_N: int = 10                  # выход по каналу M дней против позиции
    DONCHIAN_ATR_N: int = 20
    DONCHIAN_STOP_ATR: float = 2.0
    # (#donchian-live-2026-12-10) 2.0 → 1.0, решение владельца 10.12: риск live
    # = 1%; бумага — тем же числом (бумага = live). Бэктест портфеля 07.12: 2% —
    # ~90%/год при просадке −77%, 1% — ~58% при −53%, 0.5% — ~32% при −34%.
    DONCHIAN_RISK_PCT: float = 1.0             # риск на сделку, % капитала книги
    # (#donchian-risk-by-tf-2026-12-17) риск книги по таймфрейму поверх
    # DONCHIAN_RISK_PCT (бумага и live одним числом; ТФ без записи — общий риск).
    # Числа — итог /analytics/donchian-risk-sim 17.12 по правилу, заданному до
    # замера: наибольший риск сетки 0.2–1%, при котором годовая просадка книги
    # (блочный бутстреп сделок вне выборки) p95 ≤ 35% и p99 ≤ 50% при стоп-кране
    # 55%. D1 1% (p95 32%, p99 37%), H4 0.2% (26% / 30%), H1 0.2% (28% / 33%);
    # при 1% стоп-кран за год — у H4 в 53% траекторий, у H1 в 62%.
    DONCHIAN_RISK_BY_TF: str = "1d:1.0,4h:0.2,1h:0.2"
    DONCHIAN_MAX_LEVERAGE: float = 75.0        # номинал всех позиций / капитал
    DONCHIAN_START_EQUITY_USDT: float = 0.0    # 0 — RISK_EQUITY_USDT
    DONCHIAN_FUNDING_PER_DAY_PCT: float = 0.03 # лонгу, как в бэктесте
    DONCHIAN_STOP_CHECK_SEC: float = 300.0
    DONCHIAN_MAX_LATE_ENTRY_HOURS: float = 6.0 # вчерашний пробой после простоя не догоняем
    # (у книг других таймфреймов — та же доля бара: четверть)

    # ── Дончиан на любом таймфрейме (#donchian-universal-2026-12-10) ──────────
    # Правило одно в барах своего ТФ; книга на таймфрейм (1w, 1d, 4h, 1h, 15m,
    # 5m). На бумаге торгуют книги из DONCHIAN_TIMEFRAMES. Деньги — только
    # ячейкам с вердиктом accept заранее заданной проверки
    # (/analytics/donchian-tf-test?tf=…).
    # (#donchian-config-sync-2026-12-17) дефолт кода = значение render.yaml.
    # (#donchian-tf-trim-2026-12-28) решение владельца 28.12: убрать 1w, 15m и 5m.
    # 15m/5m — reject подбора 16.12 и пробы 17.12: правило ≈ случайный вход,
    # издержки 0.13–0.22R на сделку, бумажные книги 11–28.12: −182R и −291R;
    # 1w — insufficient (сделок мало для проверки). Книги вне списка с открытыми
    # позициями доводят их до выхода без новых входов (books_to_tick).
    DONCHIAN_TIMEFRAMES: str = "1d,4h,1h"
    # (#bury-cascade-2026-12-28) период фонового тика книг — свой цикл после удаления сетки
    DONCHIAN_TICK_INTERVAL_SEC: float = 20.0
    # (#donchian-signals-2026-12-28) Сделки книг из DONCHIAN_LIVE_TIMEFRAMES — подписчикам
    # в каналы VIP/FREE (services/donchian_signals.py): вход, выход, перенос стопа.
    # Вход старше MAX_ENTRY_AGE_MIN не объявляется (сервис лежал — старый пробой не
    # догоняем); перенос стопа — когда он ушёл на STOP_STEP_R исходного риска или
    # впервые в безубыток.
    DONCHIAN_SIGNALS_ENABLED: bool = True
    DONCHIAN_SIGNALS_MAX_ENTRY_AGE_MIN: float = 60.0
    DONCHIAN_SIGNALS_STOP_STEP_R: float = 0.5
    # Вариант правила по таймфрейму — фильтры таблицы владельца 10.12: "4h:ema200",
    # "1h:adx20", "15m:liquid_hours"; 11.12 — "5m:costcap" (вход, только если
    # издержки круга ≤ 0.2R). Пусто — без фильтра. Вариант идёт в деньги,
    # только если сам прошёл проверку.
    DONCHIAN_FILTERS: str = ""
    # (#donchian-exits-2026-12-11) Выход книги по таймфрейму — фиксация прибыли:
    # "15m:tp2r" (цель +2R), "5m:half1r_be" (половина на +1R, остаток в
    # безубытке и по каналу), "1h:chandelier3" (трейлинг 3 ATR). Пусто — канал,
    # как в правиле 07.12. Позиция живёт с тем выходом, с каким открыта. Выход не
    # по каналу — только бумага и dry_run, в деньги — после accept своей ячейки.
    DONCHIAN_EXITS: str = ""
    # (#donchian-wfo-2026-12-16) Таймфреймы, книги которых торгуют настройками
    # подбора (/analytics/donchian-wfo?tf=…): канал, выход, фильтры — выбор
    # walk-forward по своей группе символов. На бумаге — сразу после прогона;
    # таймфрейм выше бумаги (DONCHIAN_LIVE_TIMEFRAMES) — только при accept
    # подбора стороны и выходе, который умеет live (канал или стоп за ценой),
    # иначе правило 07.12. Пусто — правило 07.12 везде.
    # (#donchian-config-sync-2026-12-17) дефолт = render.yaml.
    # (#donchian-tf-trim-2026-12-28) те же три книги, что торгуют.
    DONCHIAN_WFO_APPLY: str = "1d,4h,1h"

    # ── Дончиан в live (#donchian-live-2026-12-10) ───────────────────────────
    # Отдельное правило перехода — services/donchian_live.py. LIVE_EXECUTION_MODE
    # и ENABLE_LIVE_ORDERS к Дончиану не относятся: режим ордера он передаёт
    # исполнителю явно.
    DONCHIAN_ENVELOPE_PCT: float = 100.0        # доля капитала робота на бирже
    # (#donchian-config-sync-2026-12-17) дефолт кода = render.yaml (с 17.12 —
    # "live"). Без ключей биржи (локально, в тестах) капитал не читается, и
    # входы остаются на бумаге.
    DONCHIAN_EXECUTION_MODE: str = "live"     # paper | dry_run | live
    DONCHIAN_LIVE_ENABLED: bool = True        # второй ключ: без него live → dry_run
    # (#donchian-tf-trim-2026-12-28) = render.yaml: деньги — книгам 1d, 4h, 1h
    # (ячейкам с accept); конверт делится поровну между ними (live_timeframes).
    DONCHIAN_LIVE_TIMEFRAMES: str = "1d,4h,1h"  # книги, которым разрешено выше бумаги
    DONCHIAN_LIVE_MAX_RISK_PCT: float = 1.0    # риск выше — блокер live
    # (#donchian-atrail-2026-12-16) стоп книги подтянулся (безубыток, трейлинг) —
    # стоп на бирже переставляется, если сдвиг от стоящего на бирже ≥ этого %;
    # меньше — не трогаем биржу (у 5m/15m стопы проверяются каждую минуту)
    DONCHIAN_LIVE_STOP_MIN_MOVE_PCT: float = 0.05
    # Изолированная маржа: убыток позиции ограничен её маржой. Плечо позиции —
    # наибольшее, при котором ликвидация дальше стопа на половину его ширины
    # плюс маржа обслуживания: при 10× ликвидация в ~9.5% от входа, а стоп
    # 2 ATR дневки у альтов 8–15% — позиция умирала бы раньше стопа.
    DONCHIAN_MARGIN_MODE: str = "isolated"
    DONCHIAN_LIQ_BUFFER_STOPS: float = 1.5
    DONCHIAN_LIQ_MMR_PCT: float = 2.0
    # Доказательства исполнения: входы dry_run с капиталом, прочитанным с
    # биржи, без «биржа отклонила бы» (контракты, плечо, потолок ордера).
    DONCHIAN_LIVE_MIN_DRY_RUN_ENTRIES: int = 3
    # Остановка live (новые входы → dry_run, открытые ведутся до выхода).
    DONCHIAN_LIVE_MAX_ORDER_FAILURES: int = 3          # отказов ордеров подряд
    DONCHIAN_LIVE_GAP_MIN_TRADES: int = 10             # сделок до проверки разрыва
    DONCHIAN_LIVE_MAX_EXECUTION_GAP_R: float = 0.10    # live хуже бумажного двойника
    # Глубже худшей просадки бэктеста при риске 1% (−53%): правило ведёт себя
    # вне проверенного. Меряется по счёту live книги.
    DONCHIAN_LIVE_MAX_DRAWDOWN_PCT: float = 55.0

    # =========================
    # FEES / COST ENGINE
    # =========================
    SPOT_TAKER_FEE: float = 0.002
    SPOT_MAKER_FEE: float = 0.002
    FUTURES_TAKER_FEE: float = 0.0005
    FUTURES_MAKER_FEE: float = 0.0002
    SLIPPAGE_BUFFER_PCT: float = 0.0002

    # =========================
    # AFFILIATE / VIP
    # =========================
    HTX_AFFILIATE_LINK: str = ""
    AFFILIATE_FREE_VIP_DAYS: int = 30
    VIP_INVITE_LINK: str = ""

    # ── HTX affiliate auto-verification ──────────────────────────────────────
    # Когда True — перед выдачей триала бот спрашивает HTX UID и проверяет его
    # через affiliate-API. Когда False — прежнее поведение (self-claim).
    HTX_AFFILIATE_VERIFY_ENABLED: bool = False
    HTX_AFFILIATE_API_KEY: str = ""
    HTX_AFFILIATE_API_SECRET: str = ""
    HTX_AFFILIATE_API_HOST: str = "api.huobi.pro"
    # Путь эндпоинта со списком приглашённых — ПОДСТАВИТЬ из affiliate-доков HTX.
    # Должен возвращать список UID, приглашённых владельцем ключа.
    HTX_AFFILIATE_INVITEES_PATH: str = "/v2/affiliate/invitees"

    # ── OKX affiliate (#okx-affiliate-2026-09-08) ────────────────────────────
    # Второй партнёрский контур. Робот торгует на OKX с 02.09, клиенты — нет:
    # льготный период выдаётся за регистрацию КЛИЕНТА по ссылке владельца, и от
    # ACTIVE_EXCHANGE это не зависит.
    OKX_AFFILIATE_LINK: str = ""
    OKX_AFFILIATE_CODE: str = ""
    # Автопроверки нет: у OKX она потребует ключей партнёрского API, которых
    # сейчас не заведено. Оставлено выключенным явно, чтобы «проверка есть»
    # нельзя было предположить по аналогии с HTX.
    OKX_AFFILIATE_VERIFY_ENABLED: bool = False

    # Один льготный период на человека — по ВСЕМ площадкам, а не по каждой.
    # Иначе один и тот же пользователь берёт месяц за HTX и ещё месяц за OKX,
    # ничем не рискуя: без автопроверки «я зарегистрировался» — это просто
    # нажатие кнопки. False разрешает по периоду на площадку.
    AFFILIATE_TRIAL_ONE_PER_USER: bool = True

    # =========================
    # PAYMENTS / CHECKOUTS
    # =========================
    PAYMENT_PENDING_EXPIRE_HOURS: int = 48

    # ── Telegram Stars (XTR) ─────────────────────────────────────────────────
    # Цена каждого тарифа в звёздах Telegram (целое число XTR).
    # Задать реальные значения в env; 0 = тариф недоступен для Stars-оплаты.
    VIP_STARS_PRICE_30: int = 0
    VIP_STARS_PRICE_90: int = 0
    # Сколько часов живёт одноразовая invite-ссылка в приватный VIP-канал.
    VIP_INVITE_EXPIRE_HOURS: int = 24

    def stars_price_for_plan(self, plan_code: str) -> int:
        return {
            "vip_30": self.VIP_STARS_PRICE_30,
            "vip_90": self.VIP_STARS_PRICE_90,
        }.get(plan_code, 0)

    # =========================
    # MARKET CONNECTIVITY
    # =========================
    MARKET_CONNECTIVITY_MAX_LATENCY_MS: int = 15000
    MARKET_CONNECTIVITY_MAX_SPREAD_PCT: float = 0.75

    @property
    def execution_market_type(self) -> str:
        """Рынок исполнения. ENABLE_FUTURES_EXECUTION → swap (шорты), иначе MARKET_TYPE."""
        return "swap" if self.ENABLE_FUTURES_EXECUTION else self.MARKET_TYPE

    @property
    def active_exchange(self) -> str:
        """(#okx-satellite-2026-09-02) Нормализованный ACTIVE_EXCHANGE.

        Fail-safe к "htx" на любом нераспознанном значении — опечатка в env
        не имеет права молча переключить биржу на несуществующий клиент или
        уронить конструктор; она обязана оставить систему на уже проверенной
        HTX, а не выбрать неопределённое поведение."""
        value = str(getattr(self, "ACTIVE_EXCHANGE", "htx") or "").strip().lower()
        return value if value in ("htx", "okx") else "htx"

    def production_blockers(self) -> list[str]:
        blockers: list[str] = []

        if self.APP_ENV == "production":
            if self.DB_AUTO_CREATE_SCHEMA:
                blockers.append("DB_AUTO_CREATE_SCHEMA must be disabled in production; run Alembic migrations")
            if self.JWT_SECRET == "dev-jwt-secret-change-me":
                blockers.append("JWT_SECRET uses development default")
            if self.OWNER_PASSWORD == "owner-password-change-me":
                blockers.append("OWNER_PASSWORD uses development default")
            if not self.OWNER_API_TOKEN:
                blockers.append("OWNER_API_TOKEN is not configured")
            if not self.TELEGRAM_BOT_TOKEN:
                blockers.append("TELEGRAM_BOT_TOKEN is not configured")
            # (#webhook-secret-blocker-2026-09-07) Секрет вебхука — единственное,
            # что отличает апдейт от Telegram от чужого POST на тот же адрес.
            # Задан → несовпадение отвергается 401. Не задан → `verify` честно
            # возвращает False и денежные ветки апдейт не принимают, но меню
            # бота отрабатывает: любой желающий может слать команды от любого
            # chat_id.
            #
            # Fail-open в самом вебхуке оставлен намеренно (иначе бот умрёт до
            # настройки), но тогда состояние обязано быть блокером готовности —
            # иначе оно видно только строчкой в логе, которую никто не читает.
            if not str(getattr(self, "TELEGRAM_WEBHOOK_SECRET", "") or ""):
                blockers.append(
                    "TELEGRAM_WEBHOOK_SECRET is not configured: bot menu accepts unverified updates"
                )
            # (#okx-satellite-2026-09-02) Только активная биржа обязана иметь
            # креденшлы — раньше HTX требовался безусловно, теперь ACTIVE_EXCHANGE
            # решает, чьи ключи проверяются. Не обе сразу: неактивная биржа не
            # используется для торговли и её отсутствующие ключи не блокер.
            if self.active_exchange == "okx":
                if not self.OKX_API_KEY or not self.OKX_API_SECRET or not self.OKX_API_PASSPHRASE:
                    blockers.append("OKX API credentials are not configured")
            else:
                if not self.HTX_API_KEY or not self.HTX_API_SECRET:
                    blockers.append("HTX API credentials are not configured")

        if self.ENABLE_LIVE_ORDERS and self.TRADING_MODE not in ["live", "live_limited"]:
            blockers.append("ENABLE_LIVE_ORDERS requires TRADING_MODE=live or live_limited")
        if self.ENABLE_LIVE_ORDERS and self.ROBOT_MODE == "paper":
            blockers.append("ENABLE_LIVE_ORDERS cannot run with ROBOT_MODE=paper")
        if self.ENABLE_LIVE_ORDERS and not self.TELEGRAM_BOT_TOKEN:
            blockers.append("live orders require Telegram owner alerts")
        # (#mode-typo-2026-09-05) Режимы сравниваются строкой: `!= "enforce"`
        # означает тень. Опечатка в значении — `eforce` вместо `enforce` —
        # молча РАЗОРУЖАЕТ работающий гейт, и отличить это от намеренной тени
        # нельзя ни в логе, ни на экране. Ровно так 05.09 и вышло при попытке
        # вооружить защёлку импульса.
        #
        # Неизвестное значение теперь блокер: опечатка обязана выглядеть как
        # ошибка, а не как настройка.
        for key, allowed in _MODE_CHOICES.items():
            value = str(getattr(self, key, "") or "").lower().strip()
            if value and value not in allowed:
                blockers.append(
                    f"{key}={value!r} is not a valid mode; expected one of "
                    f"{sorted(allowed)}. Modes are compared as strings, so an "
                    f"unrecognised value silently falls back to the permissive "
                    f"branch and disarms the gate without a word in the log"
                )

        return blockers

    @property
    def is_live_enabled(self) -> bool:
        return bool(self.ENABLE_LIVE_ORDERS or self.TRADING_MODE in ["live", "live_limited"])

    @property
    def should_auto_create_schema(self) -> bool:
        return bool(self.DB_AUTO_CREATE_SCHEMA and self.APP_ENV != "production")

    @property
    def database_url(self) -> str:
        if self.DATABASE_URL:
            url = self.DATABASE_URL
            # Render/Heroku-style URLs use the legacy "postgres://" scheme,
            # which SQLAlchemy no longer recognizes — normalize it.
            if url.startswith("postgres://"):
                url = "postgresql://" + url[len("postgres://"):]
            return url
        return (
            f"postgresql://{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}"
            f"@{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
        )

    @property
    def cors_origins(self) -> List[str]:
        defaults = ["http://localhost:3000", "http://127.0.0.1:3000"]
        extra = [o.strip() for o in self.CORS_ORIGINS.split(",") if o.strip()]
        # dedupe, сохраняя порядок
        return list(dict.fromkeys(defaults + extra))

    def max_order_notional(self, equity_usdt: float | None = None,
                           leverage: float | None = None) -> float:
        """Потолок нотионала одного ордера (#sizing-scales-with-equity-2026-09-19).

        Одна формула на сайзинг и на отправку: расхождение между ними уже
        стоило отклонённых ордеров в live при полном плане в бумаге
        (#live-notional-parity-2026-08-04).

        Доля от экспозиции замещает абсолютный потолок, когда задана и когда
        капитал известен. Неизвестный капитал (в live баланс мог не
        прочитаться) возвращает абсолютный: предохранитель обязан работать
        даже там, где размер счёта в этот момент неизвестен.
        """
        pct = float(getattr(self, "LIVE_MAX_ORDER_NOTIONAL_PCT", 0.0) or 0.0)
        absolute = float(getattr(self, "LIVE_MAX_ORDER_NOTIONAL_USDT", 0.0) or 0.0)
        if pct <= 0 or not equity_usdt or float(equity_usdt) <= 0:
            return absolute
        return float(equity_usdt) * max(1.0, float(leverage or 1.0)) * pct / 100.0

    def symbols_for(self, exchange: str | None) -> List[str]:
        """(#okx-universe-2026-09-12) Вселенная конкретной биржи."""
        raw = self.HTX_SYMBOLS
        if str(exchange or "").strip().lower() == "okx" and str(self.OKX_SYMBOLS or "").strip():
            raw = self.OKX_SYMBOLS
        return [s.strip() for s in raw.split(",") if s.strip()]

    @property
    def universe_source(self) -> str:
        """Из какого ключа взята действующая вселенная."""
        if self.active_exchange == "okx" and str(self.OKX_SYMBOLS or "").strip():
            return "OKX_SYMBOLS"
        return "HTX_SYMBOLS"

    @property
    def symbols(self) -> List[str]:
        """Вселенная биржи исполнения: её читают конфиг бота при старте и книги
        Дончиана (DONCHIAN_SYMBOLS пуст → вселенная биржи)."""
        return self.symbols_for(self.active_exchange)


settings = Settings()
