"""The Tiger adapter against the real SDK's config reader and order builders, with the network client stubbed.
Skipped when `tigeropen` is not installed (`pip install -e ".[tiger]"`)."""

from types import SimpleNamespace

import pytest

pytest.importorskip("tigeropen")

from backtester.errors import CodedError                         # noqa: E402
from backtester.paper import tiger                                # noqa: E402
from backtester.paper.orders import Order                         # noqa: E402
from backtester.paper.tiger import TigerPaperBroker               # noqa: E402


class Recorder:
    def __init__(self):
        self.orders = []

    def place_order(self, order):
        self.orders.append(order)
        return 4242


@pytest.fixture
def recorder(monkeypatch):
    rec = Recorder()
    real = tiger._load_sdk()
    monkeypatch.setattr(tiger, "_load_sdk",
                        lambda: SimpleNamespace(**{**vars(real), "TradeClient": lambda cfg: rec}))
    return rec


def props(tmp_path, account):
    f = tmp_path / "tiger_openapi_config.properties"
    f.write_text(f"tiger_id=0000000\naccount={account}\nprivate_key_pk1=dummy\n")
    return f


@pytest.mark.parametrize("account", ["U1234567", "1234567"])      # a global live account and a prime live account
def test_live_accounts_in_a_real_config_file_are_refused(tmp_path, recorder, account):
    with pytest.raises(CodedError) as e:
        TigerPaperBroker.from_config(props(tmp_path, account))
    assert e.value.code == "BT-PAPER-006"


def test_a_paper_account_in_a_real_config_file_is_accepted(tmp_path, recorder):
    b = TigerPaperBroker.from_config(props(tmp_path, "20240102030405678"))
    assert b.account_tail == "5678"


def test_the_real_sdk_builds_the_day_market_and_limit_orders_the_adapter_describes(tmp_path, recorder):
    b = TigerPaperBroker.from_config(props(tmp_path, "20240102030405678"))
    b.place(Order("SPY", 5, 100.0))
    TigerPaperBroker.from_config(props(tmp_path, "20240102030405678"), order_type="limit",
                                 limit_buffer_bps=10).place(Order("QQQ", -3, 50.0))
    mkt, lmt = recorder.orders
    assert (mkt.order_type, mkt.action, mkt.quantity, mkt.time_in_force) == ("MKT", "BUY", 5, "DAY")
    assert (mkt.contract.symbol, mkt.contract.currency, mkt.account) == ("SPY", "USD", "20240102030405678")
    assert (lmt.order_type, lmt.action, lmt.quantity, lmt.limit_price, lmt.time_in_force) == ("LMT", "SELL", 3, 49.95, "DAY")
