"""The Tiger paper adapter, tested against a fake client: nothing here touches the network.

Facts taken from Tiger's published documentation and SDK source (tigeropen 3.9.5):
- a paper account is all digits and at least 17 long, and the SDK sets `config.is_paper` from it;
- market orders and paper accounts do not support time_in_force='GTC', so every order is DAY;
- `place_order` returns the global order id; `get_positions` and `get_assets` take `account=`.
"""

import json
from types import SimpleNamespace

import pytest

from backtester import cli
from backtester.errors import CodedError
from backtester.paper import tiger
from backtester.paper.broker import DryRunBroker
from backtester.paper.ledger import Ledger, send_orders
from backtester.paper.orders import Order
from backtester.paper.tiger import TigerPaperBroker

ACCOUNT = "20240102030405678"                                       # 17 digits, as a paper account is


class FakeClient:
    def __init__(self, fail=None):
        self.placed, self.fail = [], fail

    def place_order(self, order):
        if self.fail:
            raise RuntimeError(self.fail)
        self.placed.append(order)
        return 1000 + len(self.placed)

    def get_positions(self, account=None, **kw):
        assert account == ACCOUNT
        return [SimpleNamespace(contract=SimpleNamespace(symbol="SPY"), quantity=12.0),
                SimpleNamespace(contract=SimpleNamespace(symbol="QQQ"), quantity=-5),
                SimpleNamespace(contract=SimpleNamespace(symbol="IWM"), quantity=0)]

    def get_assets(self, account=None, **kw):
        assert account == ACCOUNT
        return [SimpleNamespace(summary=SimpleNamespace(net_liquidation=98765.4))]


def fake_sdk(config=None, client=None):
    def order(kind):
        def make(account, contract, action, quantity, *rest, time_in_force="DAY"):
            return SimpleNamespace(kind=kind, account=account, contract=contract, action=action,
                                   quantity=quantity, limit_price=rest[0] if rest else None,
                                   time_in_force=time_in_force)
        return make

    class Config:
        def __init__(self, props_path=None):
            self.props_path = props_path
            self.account, self.is_paper = (config or {}).get("account", ACCOUNT), (config or {}).get("is_paper", True)

    return SimpleNamespace(stock_contract=lambda symbol, currency: SimpleNamespace(symbol=symbol, currency=currency),
                           market_order=order("MKT"), limit_order=order("LMT"),
                           TigerOpenClientConfig=Config, TradeClient=lambda cfg: client or FakeClient())


def broker(client=None, **kw):
    return TigerPaperBroker(client or FakeClient(), ACCOUNT, is_paper=True, sdk=fake_sdk(), **kw)


# --- the paper-only guard --------------------------------------------------------------------

def test_a_broker_for_a_live_account_cannot_be_built():
    with pytest.raises(CodedError) as e:
        TigerPaperBroker(FakeClient(), "U1234567", is_paper=False, sdk=fake_sdk())
    assert e.value.code == "BT-PAPER-006"


def test_a_config_for_a_live_account_is_refused(tmp_path, monkeypatch):
    f = tmp_path / "tiger_openapi_config.properties"
    f.write_text("x")
    monkeypatch.setattr(tiger, "_load_sdk", lambda: fake_sdk({"account": "U1234567", "is_paper": False}))
    with pytest.raises(CodedError) as e:
        TigerPaperBroker.from_config(f)
    assert e.value.code == "BT-PAPER-006"


def test_a_missing_config_file_names_the_problem():
    with pytest.raises(CodedError) as e:
        TigerPaperBroker.from_config("/nonexistent/tiger.properties")
    assert e.value.code == "BT-PAPER-007"


def test_a_config_with_no_account_is_refused(tmp_path, monkeypatch):
    f = tmp_path / "c.properties"
    f.write_text("x")
    monkeypatch.setattr(tiger, "_load_sdk", lambda: fake_sdk({"account": ""}))
    with pytest.raises(CodedError) as e:
        TigerPaperBroker.from_config(f)
    assert e.value.code == "BT-PAPER-007"


def test_a_missing_sdk_says_how_to_install_it(tmp_path, monkeypatch):
    f = tmp_path / "c.properties"
    f.write_text("x")
    import builtins
    real = builtins.__import__

    def no_tiger(name, *a, **k):
        if name.startswith("tigeropen"):
            raise ImportError(name)
        return real(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", no_tiger)
    with pytest.raises(CodedError) as e:
        TigerPaperBroker.from_config(f)
    assert e.value.code == "BT-PAPER-008" and "pip install" in str(e.value)


def test_a_paper_config_builds_a_broker(tmp_path, monkeypatch):
    f = tmp_path / "c.properties"
    f.write_text("x")
    client = FakeClient()
    monkeypatch.setattr(tiger, "_load_sdk", lambda: fake_sdk(client=client))
    b = TigerPaperBroker.from_config(f)
    assert b.account_tail == "5678"


# --- placing orders --------------------------------------------------------------------------

def test_a_buy_is_a_day_market_order_for_the_whole_quantity():
    client = FakeClient()
    result = broker(client).place(Order("SPY", 5, 100.0))
    sent = client.placed[0]
    assert (sent.kind, sent.action, sent.quantity, sent.time_in_force) == ("MKT", "BUY", 5, "DAY")
    assert (sent.contract.symbol, sent.contract.currency, sent.account) == ("SPY", "USD", ACCOUNT)
    assert result["status"] == "submitted" and result["id"] == 1001 and result["qty"] == 5


def test_a_sell_uses_the_absolute_quantity():
    client = FakeClient()
    broker(client).place(Order("QQQ", -7, 50.0))
    assert (client.placed[0].action, client.placed[0].quantity) == ("SELL", 7)


def test_no_order_is_ever_good_till_cancelled():
    client = FakeClient()
    for kind in ("market", "limit"):
        broker(client, order_type=kind).place(Order("SPY", 1, 100.0))
    assert [o.time_in_force for o in client.placed] == ["DAY", "DAY"]


def test_a_limit_order_is_priced_through_the_reference_price_so_it_can_fill():
    client = FakeClient()
    b = broker(client, order_type="limit", limit_buffer_bps=10)
    b.place(Order("SPY", 1, 100.0))
    b.place(Order("SPY", -1, 100.0))
    assert [o.limit_price for o in client.placed] == [100.10, 99.90]


def test_the_result_never_carries_the_full_account_number():
    result = broker().place(Order("SPY", 1, 100.0))
    assert ACCOUNT not in json.dumps(result) and result["account_tail"] == "5678"


def test_a_zero_quantity_order_is_refused():
    with pytest.raises(ValueError):
        broker().place(Order("SPY", 0, 100.0))


def test_a_failure_in_the_sdk_becomes_a_coded_error_and_names_the_reason():
    with pytest.raises(CodedError) as e:
        broker(FakeClient(fail="insufficient buying power")).place(Order("SPY", 1, 100.0))
    assert e.value.code == "BT-PAPER-009" and "insufficient buying power" in str(e.value)


def test_a_bad_order_type_is_refused():
    with pytest.raises(ValueError):
        broker(order_type="stop")


# --- reading the account ---------------------------------------------------------------------

def test_positions_are_whole_shares_by_symbol_and_zero_positions_are_dropped():
    assert broker().positions() == {"SPY": 12, "QQQ": -5}


def test_equity_is_the_net_liquidation_value():
    assert broker().equity() == pytest.approx(98765.4)


# --- sending a plan, with a record -----------------------------------------------------------

def test_every_order_sent_is_recorded_in_the_ledger(tmp_path):
    led = Ledger(tmp_path / "orders.jsonl")
    results = send_orders([Order("SPY", 3, 100.0), Order("QQQ", -2, 50.0)], DryRunBroker(), led, note="test")
    rows = led.read()
    assert [r["symbol"] for r in rows] == ["SPY", "QQQ"] and len(results) == 2
    assert all(r["status"] == "dry_run" and r["note"] == "test" and "time" in r for r in rows)
    assert rows[0]["reference_price"] == 100.0


def test_the_first_failure_is_recorded_and_stops_the_rest(tmp_path):
    led = Ledger(tmp_path / "orders.jsonl")
    client = FakeClient(fail="rejected")
    with pytest.raises(CodedError):
        send_orders([Order("SPY", 3, 100.0), Order("QQQ", -2, 50.0)], broker(client), led)
    rows = led.read()
    assert len(rows) == 1 and rows[0]["status"] == "failed" and rows[0]["code"] == "BT-PAPER-009"
    assert client.placed == []                                      # the second order was never tried


# --- bt tiger check: read-only ---------------------------------------------------------------

def test_the_check_command_reads_the_account_and_sends_nothing(tmp_path, monkeypatch, capsys):
    client = FakeClient()
    monkeypatch.setattr(TigerPaperBroker, "from_config", classmethod(lambda cls, path, **kw: broker(client)))
    cli.main(["tiger", "check", "--config", str(tmp_path / "c.properties")])
    out = capsys.readouterr().out
    assert "5678" in out and ACCOUNT not in out
    assert "98,765" in out and "SPY" in out and "No orders were sent." in out
    assert client.placed == []
