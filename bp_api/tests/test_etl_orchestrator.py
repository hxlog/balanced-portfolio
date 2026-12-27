"""编排器测试（T9）：无限追赶/退避/backlog/幂等/锁/收盘确认。"""
from __future__ import annotations

from datetime import date, datetime, time as dtime, timedelta, timezone

import pytest

import bp_etl.orchestrator as orch_mod
from bp_etl.adapters.base import Bar, NavRow
from bp_etl.channels import ChannelManager
from bp_etl.config import EtlConfig
from bp_etl.health import RunRecord
from bp_etl.orchestrator import (
    Orchestrator,
    WaveResult,
    retry_interval,
)
from bp_etl.registry import REGISTRY

CN = timezone(timedelta(hours=8))
D1 = date(2026, 11, 20)
D2 = date(2026, 11, 23)


class FakeCursor:
    def __init__(self, conn: "FakeConn") -> None:
        self.conn = conn
        self.rowcount = 0

    def __enter__(self) -> "FakeCursor":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, sql: str, params: object = None) -> None:
        self.conn.queries.append((sql, params))

    def executemany(self, sql: str, payload: list) -> None:
        self.conn.executed.append((sql, list(payload)))

    def fetchone(self) -> object:
        if not self.conn.fetchone_queue:
            return None
        value = self.conn.fetchone_queue.pop(0)
        # psycopg 行是 tuple；测试队列允许只写标量，这里统一包成单列行
        if value is not None and not isinstance(value, tuple):
            return (value,)
        return value

    def fetchall(self) -> list:
        if self.conn.fetchall_queue:
            return self.conn.fetchall_queue.pop(0)
        return []


class FakeConn:
    def __init__(
        self,
        *,
        fetchone_queue: list | None = None,
        fetchall_queue: list | None = None,
    ) -> None:
        self.fetchone_queue = list(fetchone_queue or [])
        self.fetchall_queue = list(fetchall_queue or [])
        self.queries: list[tuple[str, object]] = []
        self.executed: list[tuple[str, list]] = []
        self.committed = 0

    def cursor(self) -> FakeCursor:
        return FakeCursor(self)

    def __enter__(self) -> "FakeConn":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def commit(self) -> None:
        self.committed += 1


class FakeRunner:
    def __init__(self, spec: object, codes: list[str], bars_by_adjust: dict[str, list[Bar]]) -> None:
        self.spec = spec
        self.codes = codes
        self.bars_by_adjust = bars_by_adjust
        self.fetch_calls: list[tuple[str, int]] = []

    def universe(self, conn: object) -> list[str]:
        return list(self.codes)

    def fetch(self, adjust: str, codes: list[str], trade_date: date, channels: object) -> list:
        self.fetch_calls.append((adjust, len(codes)))
        return list(self.bars_by_adjust.get(adjust, []))


def _bar(symbol: str, d: date = D2, close: float = 10.0, adjust: str = "hfq") -> Bar:
    return Bar(symbol=symbol, trade_date=d, open=close - 1, high=close + 1,
               low=close - 2, close=close, volume=100, source="sina_kline", adjust=adjust)


def _config() -> EtlConfig:
    return EtlConfig(
        db=object(),  # type: ignore[arg-type]
        mode="on", workers=2, relay_sg=None, relay_prologue=None,
        log_level="INFO", rebuild_window=(dtime(1, 0), dtime(5, 0)),
    )


class Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []

    def __call__(self, name: str):
        def record(*args: object, **kwargs: object) -> object:
            self.calls.append((name, (args, kwargs)))
            if name == "start_run":
                return 42
            if name == "write_bars":
                return len(args[2])  # type: ignore[index]
            return None
        return record


def _patch(monkeypatch: pytest.MonkeyPatch) -> Recorder:
    rec = Recorder()
    for name in (
        "start_run", "finish_run", "record_issues", "record_source_health",
        "upsert_dataset_state", "upsert_backlog", "clear_backlog",
        "write_bars", "write_navs", "refresh_coverage",
    ):
        monkeypatch.setattr(orch_mod, name, rec(name))
    return rec


def _orchestrator(conn: FakeConn, runner: FakeRunner, *, now: datetime, lock: bool = True) -> Orchestrator:
    orch = Orchestrator(
        _config(),
        runners={runner.spec.name: runner},
        conn_factory=lambda: conn,
        channel_manager=ChannelManager(_config()),
        now_fn=lambda: now,
        sleep_fn=lambda seconds: None,
    )
    monkeypatch_attr = lambda obj, name, value: setattr(obj, name, value)  # noqa: E731
    monkeypatch_attr(orch, "_try_lock", lambda c, d: lock)
    monkeypatch_attr(orch, "_unlock", lambda c, d: None)

    def _db_coverage(
        conn: object, spec: object, trade_date: object, adjust: str, expected: int,
        codes: object = None,
    ) -> float:
        if not expected:
            return 0.0
        bars = runner.bars_by_adjust.get(adjust, [])
        return min(1.0, len(bars) / expected)

    def _db_present(conn: object, spec: object, trade_date: object, adjust: str) -> set[str]:
        return {bar.symbol for bar in runner.bars_by_adjust.get(adjust, [])}

    monkeypatch_attr(orch, "_db_coverage", _db_coverage)
    monkeypatch_attr(orch, "_db_present_symbols", _db_present)
    return orch


def test_retry_interval_is_bounded_and_never_stops() -> None:
    assert retry_interval(1) == timedelta(minutes=10)
    assert retry_interval(3) == timedelta(minutes=20)
    assert retry_interval(9) == timedelta(minutes=30)  # 封顶但永不放弃


def test_run_wave_ok_marks_state_and_clears_backlog(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = _patch(monkeypatch)
    codes = [f"{600000 + i}" for i in range(100)]
    runner = FakeRunner(REGISTRY["a_stock"], codes, {"hfq": [_bar(code) for code in codes]})
    conn = FakeConn(fetchone_queue=[None, (42,)])
    now = datetime(2026, 11, 23, 16, 0, tzinfo=CN)
    orch = _orchestrator(conn, runner, now=now)
    result = orch.run_wave("a_stock", "hfq", trade_date=D2, now=now)
    assert result.ok and result.coverage == pytest.approx(1.0)
    names = [name for name, _ in rec.calls]
    assert "upsert_dataset_state" in names
    assert "upsert_backlog" not in names
    assert "clear_backlog" in names
    # 4 次 COMMIT：拿锁后 SET 会话超时+结束事务 / 抓取前结束事务（避免 idle-in-tx）/
    # _persist 落库后 / 数据新鲜度写入后
    assert conn.committed == 4


def test_run_wave_incomplete_writes_backlog(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = _patch(monkeypatch)
    codes = [f"{600000 + i}" for i in range(100)]
    bars = [_bar(code) for code in codes[:90]]
    runner = FakeRunner(REGISTRY["a_stock"], codes, {"hfq": bars})
    conn = FakeConn(fetchone_queue=[None, (42,)])
    now = datetime(2026, 11, 23, 16, 0, tzinfo=CN)
    orch = _orchestrator(conn, runner, now=now)
    result = orch.run_wave("a_stock", "hfq", trade_date=D2, now=now)
    assert not result.ok and result.coverage == pytest.approx(0.9)
    assert result.next_retry_in == timedelta(minutes=10)
    backlog_calls = [(a, k) for name, (a, k) in rec.calls if name == "upsert_backlog"]
    assert backlog_calls
    symbols = backlog_calls[0][1]["symbols"]
    assert len(symbols) == 10
    assert "upsert_dataset_state" not in [name for name, _ in rec.calls]


def test_run_wave_before_schedule_skips(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch(monkeypatch)
    runner = FakeRunner(REGISTRY["a_stock"], ["600036"], {"hfq": [_bar("600036")]})
    conn = FakeConn()
    now = datetime(2026, 11, 23, 15, 0, tzinfo=CN)  # hfq 15:20 开始
    orch = _orchestrator(conn, runner, now=now)
    result = orch.run_wave("a_stock", "hfq", trade_date=D2, now=now)
    assert result.skipped and result.skip_reason == "before_schedule"
    assert runner.fetch_calls == []


def test_run_wave_already_done_skips(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch(monkeypatch)
    runner = FakeRunner(REGISTRY["a_stock"], ["600036"], {"hfq": [_bar("600036")]})
    conn = FakeConn(fetchone_queue=[D2])  # last_success == today（lock 已打桩）
    now = datetime(2026, 11, 23, 16, 0, tzinfo=CN)
    orch = _orchestrator(conn, runner, now=now)
    result = orch.run_wave("a_stock", "hfq", trade_date=D2, now=now)
    assert result.skipped and result.skip_reason == "already_done" and result.ok


def test_run_wave_lock_contention_skips(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch(monkeypatch)
    runner = FakeRunner(REGISTRY["a_stock"], ["600036"], {"hfq": [_bar("600036")]})
    conn = FakeConn()
    now = datetime(2026, 11, 23, 16, 0, tzinfo=CN)
    orch = _orchestrator(conn, runner, now=now, lock=False)
    result = orch.run_wave("a_stock", "hfq", trade_date=D2, now=now)
    assert result.skipped and result.skip_reason == "locked"


def test_confirmed_trade_date_rolls_back_before_close(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch(monkeypatch)
    runner = FakeRunner(REGISTRY["a_stock"], [], {})
    conn = FakeConn(fetchone_queue=[D2, D1])  # 当日候选、前一交易日
    now = datetime(2026, 11, 23, 14, 0, tzinfo=CN)  # A 股收盘确认 15:10 前
    orch = Orchestrator(_config(), runners={"a_stock": runner}, conn_factory=lambda: conn,
                        channel_manager=ChannelManager(_config()), now_fn=lambda: now)
    assert orch.confirmed_trade_date(conn, "A", now) == D1
    now2 = datetime(2026, 11, 23, 16, 0, tzinfo=CN)
    conn2 = FakeConn(fetchone_queue=[D2])
    assert orch.confirmed_trade_date(conn2, "A", now2) == D2


def test_run_due_respects_retry_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch(monkeypatch)
    codes = [f"{600000 + i}" for i in range(100)]
    runner = FakeRunner(REGISTRY["a_stock"], codes, {"hfq": []})  # 永远未达标
    conn = FakeConn(fetchone_queue=[D2])  # confirmed_trade_date 使用
    now = datetime(2026, 11, 23, 16, 0, tzinfo=CN)
    orch = Orchestrator(_config(), runners={"a_stock": runner}, conn_factory=lambda: conn,
                        channel_manager=ChannelManager(_config()), now_fn=lambda: now,
                        sleep_fn=lambda s: None)
    setattr(orch, "_try_lock", lambda c, d: True)
    setattr(orch, "_unlock", lambda c, d: None)
    outcomes = orch.run_due(now=now)
    assert {r.adjust for r in outcomes} == {"bfq", "hfq"}
    # 下一轮仍在退避窗口内：不得重复轰炸源
    outcomes2 = orch.run_due(now=now + timedelta(minutes=1))
    assert outcomes2 == []

def test_run_backlog_replays_backlog_trade_date(monkeypatch: pytest.MonkeyPatch) -> None:
    """跨日续跑必须以 backlog 自身 trade_date 重放，不能用"当前确认日"。"""
    from datetime import date as _date

    replay_dates = [_date(2026, 11, 23), _date(2026, 11, 20)]
    monkeypatch.setattr(
        orch_mod, "due_backlog_dates",
        lambda conn, dataset, adjust, now, *, limit=10: list(replay_dates),
    )
    code = "600036"
    runner = FakeRunner(REGISTRY["a_stock"], [code], {"hfq": [_bar(code)]})
    conn = FakeConn()
    now = datetime(2026, 11, 24, 16, 0, tzinfo=CN)
    orch = _orchestrator(conn, runner, now=now)
    seen: list = []

    def fake_run_wave(name: str, adjust: str, **kwargs: object) -> object:
        seen.append(kwargs.get("trade_date"))
        return orch_mod.WaveResult(
            dataset=name, adjust=adjust, trade_date=kwargs["trade_date"],  # type: ignore[arg-type]
            wave=2, ok=True,
        )

    monkeypatch.setattr(orch, "run_wave", fake_run_wave)
    # 库内覆盖未达标 → 必须按 backlog 日期重放（若达标会被对账逻辑直接清理）
    monkeypatch.setattr(orch, "_db_coverage", lambda *a, **kw: 0.0)
    monkeypatch.setattr(orch, "confirmed_trade_date", lambda c, k, now=None: _date(2026, 11, 24))
    outcomes = orch.run_backlog(now=now)
    assert seen == replay_dates * 2
    assert len(outcomes) == len(replay_dates) * 2

def test_run_backlog_clears_stale_entries_without_fetch(monkeypatch: pytest.MonkeyPatch) -> None:
    """库内覆盖已达标的历史 backlog：直接清理，不再发慢请求。"""
    from datetime import date as _date

    backlog_date = _date(2026, 11, 23)
    monkeypatch.setattr(
        orch_mod, "due_backlog_dates",
        lambda conn, dataset, adjust, now, *, limit=10: [backlog_date],
    )
    cleared: list = []
    monkeypatch.setattr(
        orch_mod, "clear_backlog",
        lambda conn, dataset, trade_date, adjust, symbols=None: cleared.append(
            (dataset, trade_date, adjust)
        ) or 1,
    )
    code = "600036"
    runner = FakeRunner(REGISTRY["a_stock"], [code], {"hfq": [_bar(code)]})
    conn = FakeConn()
    now = datetime(2026, 11, 24, 16, 0, tzinfo=CN)
    orch = _orchestrator(conn, runner, now=now)
    monkeypatch.setattr(orch, "_db_coverage", lambda *a, **kw: 1.0)
    called: list = []
    monkeypatch.setattr(orch, "run_wave", lambda *a, **kw: called.append(kw) or orch_mod.WaveResult(
        dataset="a_stock", adjust="hfq", trade_date=backlog_date, ok=True
    ))
    orch.run_backlog(now=now)
    assert called == [], "达标的历史 backlog 不应再发起抓取波次"
    assert cleared, "应清理达标 backlog"


def test_threshold_success_keeps_exact_missing_symbols_and_reconciles_without_replay(
    monkeypatch,
) -> None:
    """阈值达标仍精确记录缺失 symbol；backlog 对账按 coverage_min 清理，不再无限重放。"""
    rec = _patch(monkeypatch)
    codes = [str(600000 + i) for i in range(200)]
    runner = FakeRunner(REGISTRY["a_stock"], codes, {"hfq": [_bar(c) for c in codes[:-1]]})
    now = datetime(2026, 11, 23, 16, tzinfo=CN)
    orch = _orchestrator(FakeConn(), runner, now=now)
    result = orch.run_wave("a_stock", "hfq", trade_date=D2)
    assert result.ok and result.coverage == pytest.approx(0.995)
    missing = [kw["symbols"] for name, (_, kw) in rec.calls if name == "upsert_backlog"]
    assert missing == [["600199"]]
    assert all(len(args) == 5 and "600199" not in args[4]
               for name, (args, _) in rec.calls if name == "clear_backlog")
    monkeypatch.setattr(orch_mod, "due_backlog_dates",
                        lambda c, ds, adj, *a, **k: [D2] if adj == "hfq" else [])
    before = len(rec.calls)
    outcomes = orch.run_backlog(now=now + timedelta(hours=1))
    # 库内覆盖 0.995 >= coverage_min 0.995：对账直接清 backlog（停牌/退市天生缺失），不再重放
    assert outcomes == []
    cleared = [args[1:] for name, (args, _) in rec.calls[before:] if name == "clear_backlog"]
    assert ("a_stock", D2, "hfq") in cleared


def test_run_backlog_rotates_across_pairs(monkeypatch: pytest.MonkeyPatch) -> None:
    """limit=1 时必须轮转 (dataset, adjust)，不得让 a_stock/bfq 永久占住唯一槽位。"""
    _patch(monkeypatch)
    seen: list[tuple[str, str]] = []

    def _wave(name: str, adjust: str, **kw: object) -> WaveResult:
        seen.append((name, adjust))
        return WaveResult(dataset=name, adjust=adjust, trade_date=D2, wave=2, ok=False)

    runner_a = FakeRunner(REGISTRY["a_stock"], ["600036"], {})
    runner_e = FakeRunner(REGISTRY["etf"], ["510300"], {})
    conn = FakeConn()
    now = datetime(2026, 11, 23, 16, tzinfo=CN)
    orch = Orchestrator(
        _config(), runners={"a_stock": runner_a, "etf": runner_e},
        conn_factory=lambda: conn, channel_manager=ChannelManager(_config()),
        now_fn=lambda: now, sleep_fn=lambda s: None,
    )
    monkeypatch.setattr(orch, "_db_coverage", lambda *a, **kw: 0.0)
    monkeypatch.setattr(orch, "confirmed_trade_date", lambda c, k, now=None: D2)
    monkeypatch.setattr(orch_mod, "due_backlog_dates", lambda c, n, a, *x, **k: [D2])
    monkeypatch.setattr(orch_mod, "prune_backlog_symbols", lambda *a, **kw: 0)
    monkeypatch.setattr(orch, "run_wave", _wave)
    for _ in range(4):
        orch.run_backlog(now=now, limit=1)
    expected_pairs = [("a_stock", "bfq"), ("a_stock", "hfq"),
                      ("etf", "bfq"), ("etf", "hfq")]
    assert seen == expected_pairs, "limit=1 应按 (dataset, adjust) 轮转"


def test_nav_wave_recovers_from_database_without_requeueing_successes(monkeypatch) -> None:
    rec = _patch(monkeypatch)
    runner = FakeRunner(REGISTRY["fund_nav"], ["000001", "000002", "000003"], {})
    now = datetime(2026, 11, 23, 21, tzinfo=CN)
    conn = FakeConn()
    orch = _orchestrator(conn, runner, now=now)
    monkeypatch.setattr(orch, "_db_present_symbols", lambda *args: {"000001", "000002"})
    monkeypatch.setattr(orch, "_db_coverage", lambda *args, **kw: 2 / 3)
    rows = [NavRow("000002", D2, 1.2), NavRow("000003", D1, 9), NavRow("000004", D2, 3)]
    orch._persist(conn, runner.spec, WaveResult("fund_nav", "nav", D2), runner.codes, rows, now)
    assert [kw["symbols"] for name, (_, kw) in rec.calls if name == "upsert_backlog"] == [["000003"]]
    assert [args[1] for name, (args, _) in rec.calls if name == "write_navs"] == [[rows[0]]]


def test_force_cannot_import_future_or_before_close(monkeypatch) -> None:
    _patch(monkeypatch)
    now = datetime(2026, 11, 23, 14, tzinfo=CN)
    runner = FakeRunner(REGISTRY["a_stock"], ["600036"], {"bfq": []})
    orch = _orchestrator(FakeConn(), runner, now=now)
    for day in (D2, D2 + timedelta(days=1)):
        result = orch.run_wave("a_stock", "bfq", trade_date=day, force=True)
        assert result.skipped and not result.ok
    assert runner.fetch_calls == []


# ---------------------------------------------------------------------------
# 2026-12-27 生产崩溃修复回归：idle-in-tx / 锁释放异常 / 逐候选隔离 / 漏日重放
# ---------------------------------------------------------------------------
D0 = date(2026, 11, 19)


def test_run_wave_disables_idle_in_tx_and_commits_before_fetch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """生产 PG 有 idle_in_transaction_session_timeout=300s：抓取前必须关掉并 COMMIT。"""
    _patch(monkeypatch)
    runner = FakeRunner(REGISTRY["a_stock"], ["600036"], {"hfq": [_bar("600036")]})
    conn = FakeConn(fetchone_queue=[None])
    now = datetime(2026, 11, 23, 16, 0, tzinfo=CN)
    orch = _orchestrator(conn, runner, now=now)
    orig_fetch = runner.fetch

    def fetch(adjust: str, codes: list[str], trade_date: date, channels: object, **kw: object) -> list:
        sqls = [sql for sql, _ in conn.queries]
        assert any("SET idle_in_transaction_session_timeout = 0" in sql for sql in sqls)
        assert any("SET idle_session_timeout = 0" in sql for sql in sqls)
        # 拿锁后 SET+COMMIT、抓取前再 COMMIT：进入抓取时事务已结束
        assert conn.committed >= 2
        return orig_fetch(adjust, codes, trade_date, channels)

    runner.fetch = fetch  # type: ignore[method-assign]
    result = orch.run_wave("a_stock", "hfq", trade_date=D2, now=now)
    assert result.ok


def test_run_wave_unlock_failure_does_not_mask_result(monkeypatch: pytest.MonkeyPatch) -> None:
    """连接已断时 _unlock 抛错不得覆盖原始结果（12-27 崩溃链：unlock 失败 → connection lost）。"""
    _patch(monkeypatch)
    runner = FakeRunner(REGISTRY["a_stock"], ["600036"], {"hfq": [_bar("600036")]})
    conn = FakeConn(fetchone_queue=[None])
    now = datetime(2026, 11, 23, 16, 0, tzinfo=CN)
    orch = _orchestrator(conn, runner, now=now)

    def boom(conn: object, dataset: str) -> None:
        raise RuntimeError("the connection is lost")

    monkeypatch.setattr(orch, "_unlock", boom)
    result = orch.run_wave("a_stock", "hfq", trade_date=D2, now=now)
    assert result.ok


def test_run_wave_past_date_not_blocked_by_schedule_start(monkeypatch: pytest.MonkeyPatch) -> None:
    """补历史缺失日（trade_date < 今天）不受 schedule_start 时间门限制。"""
    _patch(monkeypatch)
    runner = FakeRunner(REGISTRY["a_stock"], ["600036"], {"hfq": [_bar("600036", d=D1)]})
    conn = FakeConn(fetchone_queue=[None])
    now = datetime(2026, 11, 23, 9, 0, tzinfo=CN)  # hfq 15:20 才开，但补的是 11-20
    orch = _orchestrator(conn, runner, now=now)
    result = orch.run_wave("a_stock", "hfq", trade_date=D1, now=now)
    assert not result.skipped and result.ok


def test_missing_trade_dates_query_window_and_guard() -> None:
    runner = FakeRunner(REGISTRY["a_stock"], [], {})
    conn = FakeConn(fetchall_queue=[[(D1,)]])
    now = datetime(2026, 11, 23, 16, 0, tzinfo=CN)
    orch = _orchestrator(conn, runner, now=now)
    assert orch.missing_trade_dates(conn, D0, D2) == [D1]
    sql, params = conn.queries[-1]
    assert "bp_trading_calendar" in sql and params == (D0, D2)
    # 从未成功过（None）不自动重放；间隔超过窗口（默认 15 天）不自动重放
    assert orch.missing_trade_dates(conn, None, D2) == []
    assert orch.missing_trade_dates(conn, date(2026, 1, 1), D2) == []


def test_run_due_isolates_candidate_exception(monkeypatch: pytest.MonkeyPatch) -> None:
    """单个 candidate 异常不得中断整轮（12-24 一异常拖垮全部 candidate 的修复）。"""
    _patch(monkeypatch)
    runner = FakeRunner(REGISTRY["a_stock"], ["600036"], {"hfq": [_bar("600036")]})
    orig_fetch = runner.fetch

    def fetch(adjust: str, codes: list[str], trade_date: date, channels: object) -> list:
        if adjust == "bfq":
            raise RuntimeError("boom bfq")
        return orig_fetch(adjust, codes, trade_date, channels)

    runner.fetch = fetch  # type: ignore[method-assign]
    conn = FakeConn()
    now = datetime(2026, 11, 23, 16, 0, tzinfo=CN)
    orch = _orchestrator(conn, runner, now=now)
    monkeypatch.setattr(orch, "confirmed_trade_date", lambda c, k, now=None: D2)
    monkeypatch.setattr(orch, "dataset_last_success", lambda c, d, a: None)
    monkeypatch.setattr(orch, "_db_coverage", lambda *a, **kw: 1.0)
    monkeypatch.setattr(orch, "_db_present_symbols", lambda *a, **kw: {"600036"})
    outcomes = orch.run_due(now=now)
    by_adjust = {item.adjust: item for item in outcomes}
    assert "bfq" not in by_adjust
    assert by_adjust["hfq"].ok


def test_run_due_replays_missed_trade_date_after_current_day(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """漏日补洞：先跑当日波次，再 force 重放漏掉的交易日，并在短事务登记 dataset 级 backlog。"""
    _patch(monkeypatch)
    import bp_etl.orchestrator as om

    ensured: list[tuple] = []
    monkeypatch.setattr(
        om,
        "ensure_backlog_date",
        lambda conn, ds, td, adj, reason, next_at: ensured.append((ds, td, adj, reason)),
    )
    runner = FakeRunner(REGISTRY["a_stock"], ["600036"], {"hfq": [_bar("600036")]})
    conn = FakeConn()
    now = datetime(2026, 11, 23, 16, 0, tzinfo=CN)
    orch = _orchestrator(conn, runner, now=now)
    monkeypatch.setattr(orch, "confirmed_trade_date", lambda c, k, now=None: D2)
    # hfq 上次成功停在 D0 → D1 漏掉
    monkeypatch.setattr(
        orch, "dataset_last_success", lambda c, d, a: D0 if a == "hfq" else D2
    )
    monkeypatch.setattr(
        orch, "missing_trade_dates", lambda c, last, td, **kw: [D1] if last == D0 else []
    )
    seen: list[tuple] = []

    def spy(name: str, adjust: str, **kw: object) -> WaveResult:
        seen.append((adjust, kw.get("trade_date"), kw.get("force")))
        return WaveResult(
            dataset=name, adjust=adjust, trade_date=kw["trade_date"],  # type: ignore[arg-type]
            wave=1, ok=True,
        )

    monkeypatch.setattr(orch, "run_wave", spy)
    orch.run_due(now=now)
    assert ("hfq", D2, False) in seen
    assert ("hfq", D1, True) in seen
    last_current = max(i for i, item in enumerate(seen) if item[1] == D2)
    first_replay = min(i for i, item in enumerate(seen) if item[1] == D1)
    assert last_current < first_replay, "当日波次必须排在历史补洞之前"
    assert ("a_stock", D1, "hfq", "missed_trade_date") in ensured


# ---------------------------------------------------------------------------
# 港股公众假期（港交所休市日不是缺失日；2026-12-25 圣诞为真实生产场景）
# ---------------------------------------------------------------------------
HK_CHRISTMAS = date(2026, 12, 25)
HK_EVE = date(2026, 12, 24)


def test_confirmed_trade_date_hk_skips_public_holiday() -> None:
    runner = FakeRunner(REGISTRY["hk_stock"], [], {})
    conn = FakeConn(fetchone_queue=[HK_CHRISTMAS, HK_EVE])
    now = datetime(2026, 12, 27, 17, 0, tzinfo=CN)  # 周日：CN 日历最近交易日 = 12-25
    orch = _orchestrator(conn, runner, now=now)
    assert orch.confirmed_trade_date(conn, "HK", now) == HK_EVE
    # 同期 A 股确认日仍是 12-25（不受港股假期影响）
    conn_cn = FakeConn(fetchone_queue=[HK_CHRISTMAS])
    assert orch.confirmed_trade_date(conn_cn, "A", now) == HK_CHRISTMAS


def test_confirmed_trade_date_hk_before_close_rolls_back_over_holiday() -> None:
    runner = FakeRunner(REGISTRY["hk_stock"], [], {})
    # 周一 12-28 10:00（港股 16:15 收盘确认前）：回退上一 CN 交易日 12-25（港股休市）→ 再退 12-24
    conn = FakeConn(fetchone_queue=[date(2026, 12, 28), HK_CHRISTMAS, HK_EVE])
    now = datetime(2026, 12, 28, 10, 0, tzinfo=CN)
    orch = _orchestrator(conn, runner, now=now)
    assert orch.confirmed_trade_date(conn, "HK", now) == HK_EVE


def test_missing_trade_dates_excludes_hk_holidays() -> None:
    runner = FakeRunner(REGISTRY["hk_stock"], [], {})
    conn = FakeConn(fetchall_queue=[[(date(2026, 12, 23),), (HK_EVE,), (HK_CHRISTMAS,)]])
    now = datetime(2026, 12, 27, 17, 0, tzinfo=CN)
    orch = _orchestrator(conn, runner, now=now)
    assert orch.missing_trade_dates(conn, date(2026, 12, 22), date(2026, 12, 28), market="HK") == [
        date(2026, 12, 23), HK_EVE,
    ]
    conn2 = FakeConn(fetchall_queue=[[(HK_EVE,), (HK_CHRISTMAS,)]])
    assert orch.missing_trade_dates(conn2, date(2026, 12, 23), date(2026, 12, 28)) == [
        HK_EVE, HK_CHRISTMAS,
    ]


def test_run_wave_hk_holiday_skips_without_fetch(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch(monkeypatch)
    runner = FakeRunner(REGISTRY["hk_stock"], ["00700"], {"bfq": []})
    conn = FakeConn()
    now = datetime(2026, 12, 25, 17, 0, tzinfo=CN)
    orch = _orchestrator(conn, runner, now=now)
    result = orch.run_wave("hk_stock", "bfq", trade_date=HK_CHRISTMAS, now=now)
    assert result.skipped and result.ok and result.skip_reason == "market_holiday"
    assert runner.fetch_calls == []


def test_run_due_skips_snapshot_replay_and_logs_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    """a_stock bfq/hfq 是实时快照口径：漏日不得自动重放（否则把当日快照当历史日写入）。"""
    rec = _patch(monkeypatch)
    runner = FakeRunner(REGISTRY["a_stock"], ["600036"], {"bfq": [], "hfq": []})
    runner.snapshot_adjusts = ("bfq", "hfq")  # type: ignore[attr-defined]
    conn = FakeConn()
    now = datetime(2026, 11, 23, 16, 0, tzinfo=CN)
    orch = _orchestrator(conn, runner, now=now)
    monkeypatch.setattr(orch, "confirmed_trade_date", lambda c, k, now=None: D2)
    monkeypatch.setattr(orch, "dataset_last_success", lambda c, d, a: D0)
    monkeypatch.setattr(orch, "missing_trade_dates", lambda c, last, td, **kw: [D1])
    seen: list[tuple] = []

    def spy(name: str, adjust: str, **kw: object) -> WaveResult:
        seen.append((adjust, kw.get("trade_date")))
        return WaveResult(dataset=name, adjust=adjust, trade_date=kw["trade_date"], ok=True)  # type: ignore[arg-type]

    monkeypatch.setattr(orch, "run_wave", spy)
    orch.run_due(now=now)
    assert ("bfq", D1) not in seen and ("hfq", D1) not in seen, "快照口径不得重放历史日"
    assert ("bfq", D2) in seen and ("hfq", D2) in seen
    issues = [i for name, (call_args, _kw) in rec.calls if name == "record_issues" for i in call_args[1]]
    assert any(getattr(i, "kind", "") == "missed_history_unsupported" for i in issues)


def test_run_backlog_coverage_uses_runner_expected_count(monkeypatch: pytest.MonkeyPatch) -> None:
    """legacy_index hfq 预期 124 只但 universe 287 只：对账分母必须用 expected_count。"""
    rec = _patch(monkeypatch)
    codes = [f"{i:06d}" for i in range(287)]
    runner = FakeRunner(REGISTRY["legacy_index"], codes, {})
    runner.expected_count = lambda conn, td, adjust="bfq": 124  # type: ignore[attr-defined]
    conn = FakeConn()
    now = datetime(2026, 11, 27, 16, 0, tzinfo=CN)
    orch = _orchestrator(conn, runner, now=now)
    monkeypatch.setattr(orch_mod, "prune_backlog_symbols", lambda *a, **kw: 0)
    monkeypatch.setattr(orch_mod, "due_backlog_dates", lambda c, n, a, now, limit=10: [D2])
    seen_expected: list[int] = []

    def fake_cov(conn_, spec, trade_date, adjust, expected, codes=None):
        seen_expected.append(expected)
        return 0.95  # >= coverage_min 0.90

    monkeypatch.setattr(orch, "_db_coverage", fake_cov)
    called: list = []
    monkeypatch.setattr(orch, "run_wave", lambda *a, **kw: called.append(kw))
    outcomes = orch.run_backlog(now=now)
    assert seen_expected and all(e == 124 for e in seen_expected)
    assert called == [] and outcomes == []
    cleared = [args[1:] for name, (args, _) in rec.calls if name == "clear_backlog"]
    assert any(item[0] == "legacy_index" for item in cleared)


def test_run_due_replays_hole_behind_last_success(monkeypatch: pytest.MonkeyPatch) -> None:
    """last_success 已推进（如 12-25）但之前漏了 12-24：run_due 仍应识别并重放该洞。"""
    _patch(monkeypatch)
    import bp_etl.orchestrator as om

    ensured: list[tuple] = []
    monkeypatch.setattr(
        om, "ensure_backlog_date",
        lambda conn, ds, td, adj, reason, next_at: ensured.append((ds, td, adj, reason)),
    )
    runner = FakeRunner(REGISTRY["fund_nav"], ["000001"], {})
    conn = FakeConn()
    now = datetime(2026, 12, 27, 17, 0, tzinfo=CN)
    orch = _orchestrator(conn, runner, now=now)
    monkeypatch.setattr(orch, "confirmed_trade_date", lambda c, k, now=None: D2)
    monkeypatch.setattr(orch, "dataset_last_success", lambda c, d, a: D2)  # 已追平
    monkeypatch.setattr(
        orch, "hole_trade_dates", lambda c, d, a, last, market: [D1] if last == D2 else []
    )
    seen: list[tuple] = []

    def spy(name: str, adjust: str, **kw: object) -> WaveResult:
        seen.append((adjust, kw.get("trade_date"), kw.get("force")))
        return WaveResult(dataset=name, adjust=adjust, trade_date=kw["trade_date"], ok=True)  # type: ignore[arg-type]

    monkeypatch.setattr(orch, "run_wave", spy)
    orch.run_due(now=now)
    assert ("nav", D1, True) in seen, "已追平状态下的历史洞必须被重放"
    assert ("fund_nav", D1, "nav", "hole_trade_date") in ensured


def test_hole_trade_dates_uses_etl_run_ok_records() -> None:
    runner = FakeRunner(REGISTRY["fund_nav"], ["000001"], {})
    conn = FakeConn(fetchall_queue=[[(D1,)], [(D1,)]])
    now = datetime(2026, 12, 27, 17, 0, tzinfo=CN)
    orch = _orchestrator(conn, runner, now=now)
    # CN 日历查询（第 1 次 fetchall）→ [D1]；ok-run 检查（第 2 次）→ [D1] 为洞
    assert orch.hole_trade_dates(conn, "fund_nav", "nav", D2, "CN") == [D1]
    sql, params = conn.queries[-1]
    assert "bp_etl_run" in sql and "status = 'ok'" in sql and "bp_etl_backlog" in sql
    assert params[1:] == ("fund_nav", "nav", "fund_nav", "nav") or params[0] == [D1]
