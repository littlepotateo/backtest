"""Dashboard pages and actions for forward tests."""

from __future__ import annotations

import pandas as pd
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse

from backtester.errors import CodedError
from backtester.forward import replay, store
from backtester.web import data as D
from backtester.web.routes import body

NY = "America/New_York"


def _now():
    return pd.Timestamp.now("UTC")


def _day(text: str | None) -> str:
    return pd.Timestamp(text).tz_convert(NY).strftime("%Y-%m-%d") if text else "never"


def chart(test: dict) -> dict:
    """Growth of 1 since the start, beside the backtest's average pace over the same number of bars."""
    back = test["registration"]["backtest"]
    daily = (1 + back["total_return"]) ** (1 / max(back["days"], 1)) - 1
    x, y, expected, days = [], [], [], []
    for e in test["entries"]:
        day = _day(e["bar"])
        if day not in days:
            days.append(day)
        x.append(pd.Timestamp(e["bar"]).tz_convert(NY).strftime("%Y-%m-%d %H:%M"))
        y.append(e["value"])
        expected.append((1 + daily) ** len(days))
    return {"x": x, "y": y, "expected": expected}


def log_rows(test: dict, limit: int = 60) -> list[dict]:
    revised = {e["bar"] for e in test["revisions"]}
    intraday = test["registration"]["interval"] not in ("1d", "1w")
    out = []
    for e in reversed(test["entries"][-limit:]):
        stamp = pd.Timestamp(e["bar"]).tz_convert(NY)
        out.append({
            "bar": stamp.strftime("%Y-%m-%d %H:%M") if intraday else _day(e["bar"]),
            "orders": ", ".join(f"{'buy' if o['qty'] > 0 else 'sell'} {abs(o['qty']):g} {o['symbol']}" for o in e["orders"]),
            "weights": ", ".join(f"{s} {w:.0%}" for s, w in e["weights"].items()) or "cash",
            "value": e["value"], "recorded": _day(e["recorded_at"]),
            "mark": " · ".join(m for m, on in (("after the day" if intraday else "recorded late", not e["on_time"]),
                                               ("revised", e["bar"] in revised)) if on),
        })
    return out


def register(app: FastAPI, env, page) -> None:
    root = env.root

    def get(test_id: str) -> dict:
        try:
            return store.load(root, test_id)
        except CodedError:
            raise HTTPException(404, "no such forward test")

    @app.get("/forward", response_class=HTMLResponse)
    def forward_list(request: Request):
        tests = store.list_tests(root)
        return page(request, "forward.html", tests=[{**t, "checked": _day(t["last_check"])} for t in tests])

    @app.get("/forward/{test_id}", response_class=HTMLResponse)
    def forward_test(request: Request, test_id: str):
        t = get(test_id)
        return page(request, "forward_test.html", t=t, reg=t["registration"], started=_day(t["registration"]["registered_at"]),
                    checked=_day(t["last_check"]), rows=log_rows(t), chart=chart(t))

    @app.post("/api/forward/start")
    async def start(request: Request):
        data = await body(request)
        try:
            days = int(data.get("days") or 63)
            run = D.safe_run_dir(env.runs_dir, str(data.get("run") or ""))
        except (ValueError, TypeError, D.NotFound):
            raise CodedError("Choose a saved result and a whole number of days.", "BT-FWD-001")
        return {"id": store.start(root, run, min_days=days, now=_now(), cache_dir=env.cache_dir)}

    # plain functions: the download blocks, so FastAPI runs these off the event loop
    @app.post("/api/forward/{test_id}/check")
    def check(test_id: str):
        return replay.check(root, test_id, now=_now())

    @app.post("/api/forward/{test_id}/stop")
    def stop(test_id: str):
        store.stop(root, test_id, _now())
        return {"ok": True}
