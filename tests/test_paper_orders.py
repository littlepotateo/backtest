"""The paper bridge's order layer: target weights become whole-share orders, and limits refuse
the whole plan rather than trading part of it. No network and no broker here."""

import pytest

from backtester.errors import CodedError
from backtester.paper.broker import DryRunBroker
from backtester.paper.orders import Limits, plan_orders

LIMITS = Limits(max_gross=1.0, max_order_value=50_000, daily_loss_stop=0.02)


def plan(**kw):
    args = dict(current={}, targets={"SPY": 0.5}, prices={"SPY": 100.0}, equity=100_000,
                limits=LIMITS)
    args.update(kw)
    return plan_orders(**args)


def test_a_target_weight_becomes_whole_shares():
    orders = plan()
    assert [(o.symbol, o.qty) for o in orders] == [("SPY", 500)]          # 50% of 100k at 100
    assert orders[0].price == 100.0


def test_only_the_difference_from_the_current_position_is_ordered():
    orders = plan(current={"SPY": 300})
    assert [(o.symbol, o.qty) for o in orders] == [("SPY", 200)]


def test_shares_round_down_and_a_zero_order_is_dropped():
    # 50% of 100k at 33 is 1515.15 shares: 1515 whole shares, never more than the weight allows
    assert plan(prices={"SPY": 33.0})[0].qty == 1515
    assert plan(current={"SPY": 500}) == []                                # already at target


def test_short_targets_go_negative_and_sell_what_is_held():
    big = Limits(max_gross=1.0, max_order_value=100_000, daily_loss_stop=0.02)
    orders = plan(targets={"SPY": -0.25}, current={"SPY": 500}, limits=big)
    assert [(o.symbol, o.qty) for o in orders] == [("SPY", -750)]


def test_a_missing_price_refuses_the_plan():
    with pytest.raises(CodedError) as e:
        plan(prices={})
    assert e.value.code == "BT-PAPER-005"


def test_an_order_above_the_per_order_cap_refuses_the_whole_plan():
    with pytest.raises(CodedError) as e:
        plan(targets={"SPY": 0.6}, equity=200_000)                         # 1200 shares = 120k
    assert e.value.code == "BT-PAPER-003"


def test_gross_exposure_above_the_limit_refuses_the_plan():
    with pytest.raises(CodedError) as e:
        plan(targets={"SPY": 0.5, "QQQ": 0.6}, prices={"SPY": 100.0, "QQQ": 100.0},
             limits=Limits(max_gross=1.0, max_order_value=100_000, daily_loss_stop=0.02))
    assert e.value.code == "BT-PAPER-004"


def test_the_kill_switch_stops_all_orders():
    with pytest.raises(CodedError) as e:
        plan(kill_switch=True)
    assert e.value.code == "BT-PAPER-001"


def test_a_daily_loss_beyond_the_stop_stops_new_orders():
    with pytest.raises(CodedError) as e:
        plan(equity=97_000, day_start_equity=100_000)                      # down 3% > 2%
    assert e.value.code == "BT-PAPER-002"
    # a smaller loss does not stop trading
    assert plan(equity=99_000, day_start_equity=100_000)


def test_dry_run_broker_records_what_it_would_send_and_sends_nothing():
    broker = DryRunBroker()
    for o in plan(targets={"SPY": 0.2, "QQQ": -0.1}, prices={"SPY": 100.0, "QQQ": 50.0}):
        broker.place(o)
    assert [(o.symbol, o.qty) for o in broker.sent] == [("QQQ", -200), ("SPY", 200)]
    assert all(r["status"] == "dry_run" for r in broker.results)
