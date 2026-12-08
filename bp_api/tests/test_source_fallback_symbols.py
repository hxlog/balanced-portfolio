"""多源降级的符号方向测试（2026-12-03 数据污染事故回归）。

crypto_yfinance 同时承载 BTC-USD 与美股 ETF（VOO/IEF/TLT/SGOV/VXUS/IAUM/GLD）。
Yahoo 429 时若把 btc_cme_sina（BTC 期货价 3k~126k）降级写给 ETF，会静默污染回测
（生产实测 4,068 行/标的）。这里锁定：非 BTC 标的的降级链只能是 us_sina。
"""
from __future__ import annotations

import datetime as dt

import pandas as pd
import pytest
import requests


def _frame(close: float = 100.0) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "trade_date": [dt.date(2026, 12, 2)],
            "open": [close],
            "high": [close],
            "low": [close],
            "close": [close],
            "volume": [1],
        }
    )


def test_non_btc_crypto_yfinance_uses_us_sina(monkeypatch):
    from bp_ingest import sources

    calls: list[str] = []

    class _Failing:
        def fetch(self, symbol, start, end, extra):  # noqa: ANN001
            raise requests.exceptions.ConnectionError("Yahoo 429")

    class _Ok:
        def fetch(self, symbol, start, end, extra):  # noqa: ANN001
            calls.append(symbol)
            return _frame(679.17)

    monkeypatch.setattr(
        sources, "get_adapter", lambda name: _Failing() if name == "crypto_yfinance" else _Ok()
    )
    out = sources.fetch_with_fallback(
        "crypto_yfinance", "VOO", dt.date(2026, 12, 1), dt.date(2026, 12, 2)
    )
    assert calls == ["VOO"], calls
    assert out["close"].iloc[-1] == pytest.approx(679.17)


def test_btc_still_uses_btc_cme_fallback(monkeypatch):
    from bp_ingest import sources

    calls: list[str] = []

    class _Failing:
        def fetch(self, symbol, start, end, extra):  # noqa: ANN001
            raise requests.exceptions.ConnectionError("Yahoo 429")

    class _Ok:
        def fetch(self, symbol, start, end, extra):  # noqa: ANN001
            calls.append(symbol)
            return _frame(70000.0)

    monkeypatch.setattr(
        sources, "get_adapter", lambda name: _Failing() if name == "crypto_yfinance" else _Ok()
    )
    sources.fetch_with_fallback(
        "crypto_yfinance", "BTC-USD", dt.date(2026, 12, 1), dt.date(2026, 12, 2)
    )
    assert calls == ["BTC-USD"], calls

def test_hk_index_tx_prefix_preserves_case() -> None:
    from bp_ingest.sources import _tx_market_prefix

    assert _tx_market_prefix("hkHSTECH") == "hkHSTECH"
    assert _tx_market_prefix("06936") == "sh06936"  # 数字港股走 ETL，不在此路径
