"""清洗 OHLC 一致性夹取（纯函数）。"""
from bp_api.quant.cleaning import _clamp_ohlc


def test_clamp_ohlc_fixes_interpolated_inconsistency() -> None:
    # 线性插值后的 high 低于真实 close、low 高于 close
    o, h, l = _clamp_ohlc(100.0, 99.0, 98.0, 102.0)
    assert h == 100.0 and l == 99.0 and o == 99.0
    # open 高于 close 时 high 也要 >= open
    o, h, l = _clamp_ohlc(100.0, 105.0, 101.0, 95.0)
    assert h == 105.0 and l == 95.0
    # 缺失值保持 None（审计对 NULL 不判违法）
    o, h, l = _clamp_ohlc(100.0, None, None, None)
    assert (o, h, l) == (None, None, None)
    # 正常 OHLC 不变
    assert _clamp_ohlc(100.0, 99.0, 101.0, 98.0) == (99.0, 101.0, 98.0)
