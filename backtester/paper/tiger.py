"""Tiger Brokers paper-trading adapter.

Paper accounts only: a broker cannot be built for a live account, and there is no switch for it.
Every order is a DAY order, because Tiger's documentation says paper accounts and market orders do
not support good-till-cancelled. Credentials live in Tiger's own properties file outside the
repository (default ~/.tigeropen/tiger_openapi_config.properties, or BACKTEST_TIGER_CONFIG); nothing
here reads or prints the key, and results carry only the last four digits of the account.

Written against tigeropen 3.9.5 (TradeClient.place_order / get_positions / get_assets) and tested with a
fake client. It has not been run against Tiger's servers.
"""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

from backtester.errors import CodedError
from backtester.paper.orders import Order

DEFAULT_CONFIG = "~/.tigeropen/tiger_openapi_config.properties"
ORDER_TYPES = ("market", "limit")


def _load_sdk():
    try:
        from tigeropen.common.util.contract_utils import stock_contract
        from tigeropen.common.util.order_utils import limit_order, market_order
        from tigeropen.tiger_open_config import TigerOpenClientConfig
        from tigeropen.trade.trade_client import TradeClient
    except ImportError as e:
        raise CodedError("The Tiger SDK is not installed. Install it with: pip install tigeropen", "BT-PAPER-008") from e
    return SimpleNamespace(stock_contract=stock_contract, limit_order=limit_order, market_order=market_order,
                           TigerOpenClientConfig=TigerOpenClientConfig, TradeClient=TradeClient)


class TigerPaperBroker:
    def __init__(self, client, account: str, *, is_paper: bool, sdk=None, order_type: str = "market",
                 limit_buffer_bps: float = 10.0) -> None:
        if not is_paper:
            raise CodedError("This is not a Tiger paper account. The bridge sends orders to paper accounts only.",
                             "BT-PAPER-006")
        if order_type not in ORDER_TYPES:
            raise ValueError(f"order_type must be one of {ORDER_TYPES}")
        self.client, self.account = client, str(account)
        self.order_type, self.limit_buffer_bps = order_type, float(limit_buffer_bps)
        self._sdk = sdk or _load_sdk()

    @property
    def account_tail(self) -> str:
        return self.account[-4:]

    @classmethod
    def from_config(cls, path=None, **kw) -> "TigerPaperBroker":
        path = Path(path or os.environ.get("BACKTEST_TIGER_CONFIG") or DEFAULT_CONFIG).expanduser()
        if not path.exists():
            raise CodedError(f"No Tiger config was found at {path}. Put your Tiger properties file there, or pass --config.",
                             "BT-PAPER-007")
        sdk = _load_sdk()
        config = sdk.TigerOpenClientConfig(props_path=str(path))
        account = str(getattr(config, "account", "") or "")
        if not account:
            raise CodedError(f"The Tiger config at {path} names no account.", "BT-PAPER-007")
        if not getattr(config, "is_paper", False):
            raise CodedError("The account in the Tiger config is not a paper account. The bridge sends orders to paper "
                             "accounts only.", "BT-PAPER-006")
        return cls(sdk.TradeClient(config), account, is_paper=True, sdk=sdk, **kw)

    def place(self, order: Order) -> dict:
        if order.qty == 0:
            raise ValueError("order quantity is zero")
        action = "BUY" if order.qty > 0 else "SELL"
        quantity = int(abs(order.qty))
        try:
            contract = self._sdk.stock_contract(order.symbol, "USD")
            if self.order_type == "limit":
                # priced a little through the reference price so it can fill, never beyond the buffer
                sign = 1 if order.qty > 0 else -1
                price = round(order.price * (1 + sign * self.limit_buffer_bps / 10_000), 2)
                tiger_order = self._sdk.limit_order(self.account, contract, action, quantity, price, time_in_force="DAY")
            else:
                tiger_order = self._sdk.market_order(self.account, contract, action, quantity, time_in_force="DAY")
            order_id = self.client.place_order(tiger_order)
        except Exception as e:
            raise CodedError(f"Tiger did not take the {action} order for {order.symbol}: {e}", "BT-PAPER-009") from e
        return {"status": "submitted", "id": order_id if order_id is not None else getattr(tiger_order, "id", None),
                "symbol": order.symbol, "qty": order.qty, "order_type": self.order_type,
                "account_tail": self.account_tail}

    def positions(self) -> dict[str, int]:
        try:
            rows = self.client.get_positions(account=self.account) or []
        except Exception as e:
            raise CodedError(f"Tiger did not return the positions: {e}", "BT-PAPER-009") from e
        shares = {p.contract.symbol: int(round(float(p.quantity))) for p in rows}
        return {s: n for s, n in shares.items() if n}

    def equity(self) -> float:
        try:
            assets = self.client.get_assets(account=self.account)
            return float(assets[0].summary.net_liquidation)
        except Exception as e:
            raise CodedError(f"Tiger did not return the account value: {e}", "BT-PAPER-009") from e
