from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]


def test_background_loops_emit_structured_log_events():
    main = (ROOT / "apps/api/main.py").read_text(encoding="utf-8")

    for event in [
        "subscription_watchdog_check",
        "telegram_delivery_retry",
        "payment_reconciliation",
        "donchian_tick",
        "donchian_loop_error",
    ]:
        assert event in main

    assert main.count("log_event(") >= 10


def test_donchian_loop_has_single_sleep_interval():
    """(#bury-cascade-2026-12-28) В теле цикла книг ровно одна пауза, и её задаёт
    DONCHIAN_TICK_INTERVAL_SEC: две паузы — вдвое реже тик и проверка стопов."""
    main = (ROOT / "apps/api/main.py").read_text(encoding="utf-8")
    loop = main.split("async def background_donchian_loop():", 1)[1].split("\nasync def ", 1)[0]
    body = loop.split("while donchian_loop_enabled:", 1)[1]

    assert body.count("await asyncio.sleep(") == 1, "в теле цикла книг должна быть ровно одна пауза"
    assert "DONCHIAN_TICK_INTERVAL_SEC" in body, "период тика должен приходить из настройки"


def test_donchian_loop_does_not_depend_on_other_contours():
    """Тик книг жил в цикле сетки и молча не шёл бы без её модуля."""
    main = (ROOT / "apps/api/main.py").read_text(encoding="utf-8")
    loop = main.split("async def background_donchian_loop():", 1)[1].split("\nasync def ", 1)[0]
    assert "grid" not in loop.lower()
    assert "asyncio.create_task(background_donchian_loop())" in main


def test_http_request_middleware_adds_request_ids_and_structured_logs():
    main = (ROOT / "apps/api/main.py").read_text(encoding="utf-8")

    assert '@app.middleware("http")' in main
    assert 'request.headers.get("X-Request-ID") or uuid4().hex' in main
    assert 'response.headers["X-Request-ID"] = request_id' in main
    assert '"request_completed"' in main
    assert '"request_error"' in main
    assert 'duration_ms' in main
