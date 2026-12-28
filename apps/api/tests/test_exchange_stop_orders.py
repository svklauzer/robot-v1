"""Стоп-лосс на бирже: формы запросов OKX и HTX (#exchange-stop-2026-09-16).

Настоящий ccxt без сети: постановка условного стопа по рынку, список и снятие
алгоритмических стопов. Этими методами клиента книги Дончиана ставят и
переставляют стоп на бирже (purpose dchsl).

(#bury-cascade-2026-12-28) Сверка стопов направленного контура
(services/exchange_stop.py) удалена вместе с каскадом — здесь остались только
запросы бирж.
"""
from __future__ import annotations

import ccxt
import pytest

from services.htx_client import HTXClient
from services.live_executor import LiveExecutor
from services.okx_client import OKXClient
from tests.test_live_margin_mode import _swap_market

SYMBOL = "XRP/USDT:USDT"
ROUTING = {"market_type": "swap", "exchange_symbol": SYMBOL, "base_symbol": "XRP/USDT",
           "side": "short", "leverage": 1, "margin_mode": "isolated"}


# ── запросы бирж ───────────────────────────────────────────────────────────────
@pytest.fixture
def direct_retry(monkeypatch):
    monkeypatch.setattr(OKXClient, "_retry", lambda self, fn, *a, **k: fn(*a, **k))
    monkeypatch.setattr(HTXClient, "_retry", lambda self, fn, *a, **k: fn(*a, **k))


def _stop_params(exchange_client, hedged=False):
    return LiveExecutor.order_params(
        client_id=exchange_client.make_client_order_id("slexch"), market_type="swap", side="buy",
        reduce_only=True, margin_mode="isolated", hedged=hedged,
        position_side_key=exchange_client.POSITION_SIDE_PARAM,
    )


def _okx(direct_retry):
    ex = ccxt.okx({"apiKey": "k", "secret": "s", "password": "p"})
    ex.set_markets([_swap_market("XRP-USDT-SWAP", 0.01)])
    client = OKXClient.__new__(OKXClient)
    client.exchange = ex
    return client, ex


def _htx(direct_retry):
    ex = ccxt.htx({"apiKey": "k", "secret": "s"})
    ex.set_markets([_swap_market("XRP-USDT", 1)])
    client = HTXClient.__new__(HTXClient)
    client.exchange = ex
    return client, ex


def test_okx_stop_is_a_reduce_only_market_conditional(direct_retry):
    client, ex = _okx(direct_retry)
    sent = []
    ex.privatePostTradeOrderAlgo = lambda req: sent.append(req) or {
        "code": "0", "data": [{"algoId": "777", "sCode": "0", "sMsg": ""}]}

    order = client.create_stop_loss_order(SYMBOL, "buy", 1.5, 1.5075, _stop_params(client))

    assert order["id"] == "777"
    body = sent[0]
    assert body["ordType"] == "conditional" and body["slTriggerPx"] == "1.5075"
    assert body["slOrdPx"] == "-1", "стоп обязан исполняться по рынку"
    assert body["reduceOnly"] is True and body["tdMode"] == "isolated"
    assert body["sz"] == "1.5" and body["side"] == "buy"


def test_okx_stop_in_long_short_mode_names_the_position(direct_retry):
    client, ex = _okx(direct_retry)
    sent = []
    ex.privatePostTradeOrderAlgo = lambda req: sent.append(req) or {
        "code": "0", "data": [{"algoId": "1", "sCode": "0"}]}

    client.create_stop_loss_order(SYMBOL, "buy", 1.5, 1.5075, _stop_params(client, hedged=True))

    assert sent[0]["posSide"] == "short" and "reduceOnly" not in sent[0]


def test_okx_lists_and_cancels_algo_stops(direct_retry):
    client, ex = _okx(direct_retry)
    calls = {}
    ex.privateGetTradeOrdersAlgoPending = lambda req: calls.setdefault("fetch", req) and {
        "code": "0", "data": [{"algoId": "777", "instId": "XRP-USDT-SWAP", "ordType": "conditional",
                               "clOrdId": "rbtslexch0a1b2c3d", "side": "buy", "sz": "1.5", "slTriggerPx": "1.5075", "slOrdPx": "-1",
                               "state": "live", "reduceOnly": "true", "cTime": "1"}]}
    ex.privatePostTradeCancelAlgos = lambda req: calls.setdefault("cancel", req) and {
        "code": "0", "data": [{"algoId": "777", "sCode": "0"}]}

    stops = [LiveExecutor._normalize_stop(o) for o in client.fetch_open_stop_orders(SYMBOL)]
    client.cancel_stop_order("777", SYMBOL)

    assert calls["fetch"] == {"instId": "XRP-USDT-SWAP", "ordType": "conditional"}
    assert stops == [{"order_id": "777", "client_order_id": "rbtslexch0a1b2c3d", "side": "buy",
                      "trigger": 1.5075, "contracts": 1.5}]
    assert calls["cancel"] == [{"algoId": "777", "instId": "XRP-USDT-SWAP"}]


def test_htx_stop_goes_to_v5_algo_as_sl(direct_retry):
    client, ex = _htx(direct_retry)
    sent = []
    ex.contractPrivatePostV5AlgoOrder = lambda req: sent.append(req) or {
        "code": 200, "message": "Success", "data": [{"algo_id": "15", "algo_client_order_id": None}]}

    params = _stop_params(client)
    order = client.create_stop_loss_order(SYMBOL, "buy", 2, 1.5075, params)

    assert order["id"] == "15"
    body = sent[0]
    assert body["type"] == "sl" and body["sl_trigger_price"] == "1.5075"
    assert "sl_order_price" not in body, "цена ордера превратила бы стоп в лимитный"
    assert body["margin_mode"] == "isolated" and body["volume"] == "2"
    assert str(body["algo_client_order_id"]) == params["clientOrderId"]
    assert not {"reduceOnly", "clientOrderId", "marginMode", "stopLossPrice"} & set(body)


def test_htx_lists_and_cancels_sl_stops(direct_retry):
    client, ex = _htx(direct_retry)
    calls = {}
    ex.contractPrivateGetV5AlgoOrderOpens = lambda req: calls.setdefault("fetch", req) and {
        "code": 200, "data": [{"algo_id": "15", "algo_client_order_id": "770123456789012",
                               "contract_code": "XRP-USDT", "side": "buy", "type": "sl",
                               "volume": "2", "sl_trigger_price": "1.5075", "state": "new",
                               "created_time": "1"}]}
    ex.contractPrivatePostV5AlgoCancelOrders = lambda req: calls.setdefault("cancel", req) and {
        "code": 200, "data": [{"algo_id": "15"}]}

    stops = [LiveExecutor._normalize_stop(o) for o in client.fetch_open_stop_orders(SYMBOL)]
    client.cancel_stop_order("15", SYMBOL)

    assert calls["fetch"] == {"contract_code": "XRP-USDT", "type": "sl"}
    assert stops == [{"order_id": "15", "client_order_id": "770123456789012", "side": "buy",
                      "trigger": 1.5075, "contracts": 2.0}]
    assert calls["cancel"] == [{"contract_code": "XRP-USDT", "algo_id": "15"}]
