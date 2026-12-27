"""API 请求/响应模型(pydantic v2)。"""

from __future__ import annotations

import math
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, Field, ValidationInfo, field_validator, model_validator

from .api_tokens import ALLOWED_SCOPES

Quadrant = str  # overheat / stagflation / recovery / recession
Method = str
Ratio = str

DEFAULT_MAX_WEIGHT = 1.0 / 3.0
DEFAULT_BENCHMARK_KEY = "bond6040"
DEFAULT_DESCRIPTION = "组合描述"
DEFAULT_RISK_FREE_RATE = 0.015


class AssetOut(BaseModel):
    symbol: str
    source: str
    category: Optional[str] = None
    name: Optional[str] = None
    asset_class: Optional[str] = None
    vendor: Optional[str] = None       # 数据供应商中文短名(东财/新浪/腾讯/中金所/中债)
    adjust: Optional[str] = None       # 复权类型: bfq/hfq(仅 ETF 有; None 表示不复权/不适用)


class AssetIn(BaseModel):
    symbol: str
    source: str
    quadrant: Quadrant
    display_name: Optional[str] = None


class PortfolioPayloadBase(BaseModel):
    name: str = Field(default="我的组合")
    description: str = Field(default=DEFAULT_DESCRIPTION)
    method: Method = "quadrant_inner_sharpe_outer_rp"
    ratio: Ratio = "sharpe"
    lookback_days: int = Field(default=156, ge=2, le=5000)
    start_date: date
    benchmark_key: str = DEFAULT_BENCHMARK_KEY
    max_weight: float = Field(default=DEFAULT_MAX_WEIGHT, gt=0, le=1, allow_inf_nan=False)
    rebalance_band: float = Field(default=0.05, ge=0, le=1, allow_inf_nan=False)
    risk_free_rate: Optional[float] = Field(default=None, allow_inf_nan=False)
    # 手续费(双边, 万分之几): 买入/卖出均缴; 默认万1.5 = 0.00015
    fee_rate: float = Field(default=0.00015, ge=0, le=0.1)
    # 滑点(双边, 买卖均缴); 默认万1.5 = 0.00015
    slippage_rate: float = Field(default=0.00015, ge=0, le=0.1)
    # 印花税(单边, 仅卖出): A股默认 0.05% = 0.0005
    stamp_duty_rate: float = Field(default=0.0005, ge=0, le=0.01)
    assets: list[AssetIn]

    @field_validator("max_weight")
    @classmethod
    def _max_weight_range(cls, v: float) -> float:
        if not (0 < v <= 1):
            raise ValueError("单资产最大权重须在 (0, 1] 之间")
        return v

    @field_validator("max_weight", "rebalance_band", "risk_free_rate")
    @classmethod
    def _round4(cls, v: Optional[float], info: ValidationInfo) -> Optional[float]:
        """数值统一 round4, 与 repositories._r4(Decimal HALF_UP, PG numeric round)同口径,
        拦截前端 toFixed/百分号换算的浮点 epsilon(如 0.07000000000000001)。"""
        if v is None:
            return None
        fv = float(v)
        if not math.isfinite(fv):
            raise ValueError("数值必须有限")
        d = Decimal(str(fv)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
        out = float(d)
        # 1e-6 这类在入库精度下等于 0 的上限不能静默通过。
        if info.field_name == "max_weight" and out <= 0:
            raise ValueError("单资产最大权重须大于 0")
        return out

    @field_validator("fee_rate", "slippage_rate", "stamp_duty_rate")
    @classmethod
    def _round6(cls, v: Optional[float]) -> Optional[float]:
        """费率按 DB 6 位小数口径归一，保留 0.00015 等万分级费率。"""
        if v is None:
            return None
        fv = float(v)
        if not math.isfinite(fv):
            raise ValueError("数值必须有限")
        d = Decimal(str(fv)).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
        return float(d)

    @field_validator("risk_free_rate")
    @classmethod
    def _risk_free_default(cls, v: Optional[float]) -> Optional[float]:
        return v

    @model_validator(mode="after")
    def _risk_free_required_for_sharpe(self):
        # 当未显式传入 risk_free_rate 时保留 None，由仓库层从 bp_admin_settings 读取动态默认值 (默认 0.015)
        return self


class CreatePortfolioIn(PortfolioPayloadBase):
    pass


class UpdatePortfolioIn(PortfolioPayloadBase):
    pass


class LoginIn(BaseModel):
    email: str
    password: str
    otp_code: Optional[str] = None


class ChangePasswordIn(BaseModel):
    old_password: str
    new_password: str


class CreateUserIn(BaseModel):
    email: str
    password: str
    portfolio_limit: Optional[int] = Field(default=3, ge=0)  # null = 无限
    can_manage_assets: bool = False


class ApiTokenCreateIn(BaseModel):
    """超管签发对外 API token 的请求体。"""

    name: str = Field(min_length=1, max_length=100)
    scopes: list[str] = Field(default_factory=lambda: ["quotes"])
    expires_at: Optional[datetime] = None

    @field_validator("name")
    @classmethod
    def _strip_name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("token 名称不能为空")
        return v

    @field_validator("scopes")
    @classmethod
    def _validate_scopes(cls, v: list[str]) -> list[str]:
        values = [s.strip() for s in v if s.strip()]
        if not values:
            raise ValueError("至少选择一个 scope")
        invalid = sorted(set(values) - ALLOWED_SCOPES)
        if invalid:
            raise ValueError(f"非法 scope: {', '.join(invalid)}")
        return list(dict.fromkeys(values))


class ApiTokenOut(BaseModel):
    """token 元数据（不含明文与 hash）。"""

    token_id: UUID
    name: str
    prefix: str
    scopes: list[str]
    user_id: Optional[int] = None
    expires_at: Optional[datetime] = None
    revoked_at: Optional[datetime] = None
    last_used_at: Optional[datetime] = None
    created_by: Optional[int] = None
    created_at: datetime


class UpdateUserIn(BaseModel):
    portfolio_limit: Optional[int] = None
    status: Optional[str] = None
    can_manage_assets: Optional[bool] = None


class SetDemoIn(BaseModel):
    is_demo: bool


class CopyPortfolioIn(BaseModel):
    name: Optional[str] = None


class ReorderPortfoliosIn(BaseModel):
    ordered_ids: list[int]


class VerifyTotpIn(BaseModel):
    code: str


class SetupTotpIn(BaseModel):
    current_code: Optional[str] = None


class DisableTotpIn(BaseModel):
    code: str


class AssetAdminIn(BaseModel):
    symbol: str
    source: str
    name: str
    category: Optional[str] = None
    start_date: Optional[date] = None
    is_deleted: int = 0
    adjust: Optional[str] = None      # 复权: bfq/hfq; 仅 ETF 类目生效, 写入 extra_params


class AssetSelectableIn(BaseModel):
    selectable: bool


class AssetProbeIn(BaseModel):
    """probe 端点可选 body: 数据源适配器 extra 透传(如 ETF 的 adjust / 债券的 indicator)。"""
    extra_params: dict = Field(default_factory=dict)


class CoverageAssetIn(BaseModel):
    """覆盖预览的最小资产标识(只有 key 两件套)。

    刻意不复用 `AssetIn`: 它的 `quadrant` 是必填, 而覆盖判定与象限无关 ——
    复用会逼前端为「只是预览一下」而补一个无意义的象限字段。
    """
    symbol: str
    source: str


class CoveragePreviewIn(BaseModel):
    """「保存并重算」前预览: 这批资产在给定回测起点下是否已被行情覆盖。

    lookback 与组合编辑表单里的一致(默认 156); min_window 不对外暴露 —— 它是
    服务端参数(BP_MIN_WINDOW), 由端点自己注入, 免得两个口径。
    """
    assets: list[CoverageAssetIn]
    start_date: date
    lookback_days: int = Field(default=156, ge=2)


class TaskOut(BaseModel):
    task_id: str
    task_type: str
    status: str
    portfolio_id: Optional[int] = None
    progress_current: int = 0
    progress_total: int = 1
    progress_message: Optional[str] = None
    result: dict = {}
    error: Optional[str] = None


class PortfolioOut(BaseModel):
    portfolio_id: int
    name: str
    method: str
    ratio: str
    lookback_days: int
    start_date: date
    effective_start_date: Optional[date] = None
    benchmark_symbol: str
    benchmark_source: str
    is_demo: bool
    status: str
    owner_user_id: Optional[int] = None
    risk_free_rate: float = 0
    fee_rate: float = 0
    slippage_rate: float = 0
    stamp_duty_rate: float = 0
    result_version: int = 1
    result_updated_at: Optional[str] = None
    data_as_of_date: Optional[date] = None
    error: Optional[str] = None
    assets: list[dict] = []


class NavPoint(BaseModel):
    trade_date: date
    nav: float
    benchmark_nav: Optional[float] = None
    ret: Optional[float] = None
    bench_ret: Optional[float] = None


class RebalanceOut(BaseModel):
    trade_date: date
    reason: Optional[str]
    target_weights: dict
    prev_weights: Optional[dict] = None
    delta: Optional[dict] = None
    quadrant_weights: Optional[dict] = None
    max_deviation: Optional[float] = None


class ResultOut(BaseModel):
    portfolio: PortfolioOut
    nav: list[NavPoint]
    rebalances: list[RebalanceOut]
    metrics: dict           # {portfolio: {...}, benchmark: {...}}
    holdings: list[dict]    # 当期持仓 [{symbol, source, name, quadrants, weight}]
    quadrant_weights: Optional[dict] = None
    corr: dict              # {labels, matrix}
    attribution: Optional[dict] = None  # 绩效归因 {summary, assets[], rebalances[]}
    method: Optional[str] = None
    available_methods: list[str] = []
    method_summaries: list[dict] = []


# ---------------------------------------------------------------------------
# P4 一篮子资产风险平价（/api/basket/*）
# ---------------------------------------------------------------------------
class BasketAssetIn(BaseModel):
    """篮子成分的最小标识。与象限无关，故不含 quadrant 字段。"""

    symbol: str = Field(min_length=1)
    source: str = Field(min_length=1)

    @field_validator("symbol", "source")
    @classmethod
    def _strip_non_empty(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("symbol/source 不能为空")
        return v


class BasketOptimizeIn(BaseModel):
    """POST /api/basket/optimize 请求体。"""

    assets: list[BasketAssetIn] = Field(min_length=1, max_length=64)
    method: str = "risk_parity"
    lookback_days: int = Field(default=156, ge=2, le=5000)
    risk_free: Optional[float] = Field(default=None, allow_inf_nan=False)
    max_weight: Optional[float] = Field(default=None, gt=0, le=1, allow_inf_nan=False)
    risk_budget: Optional[dict[str, float]] = None
    start: Optional[date] = None
    end: Optional[date] = None

    @model_validator(mode="after")
    def _check_date_range(self):
        if self.start is not None and self.end is not None and self.start > self.end:
            raise ValueError("start 不能晚于 end")
        return self


class BasketBacktestIn(BasketOptimizeIn):
    """POST /api/basket/backtest 请求体：优化参数 + 再平衡漂移带 + 交易成本。

    交易成本默认与 `quant/basket.py` 的 DEFAULT_* 常量一致（佣金 0.03%、滑点 0.10%、
    卖出印花税 0.10%），保证回测/服务端重算/前端展示都是「扣费后」口径。
    """

    rebalance_band: float = Field(default=0.05, ge=0.0, le=1.0)
    # 手续费/滑点（双边，按换手）；印花税（卖出单边）。
    fee_rate: float = Field(default=0.0003, ge=0.0, le=0.1)
    slippage_rate: float = Field(default=0.001, ge=0.0, le=0.1)
    stamp_duty_rate: float = Field(default=0.001, ge=0.0, le=0.01)


# ---------------------------------------------------------------------------
# 一篮子资产持久化（/api/baskets/*）
# ---------------------------------------------------------------------------
class BasketSaveIn(BaseModel):
    """POST /api/baskets：保存当前篮子配置。"""

    name: str = Field(min_length=1, max_length=80)
    description: Optional[str] = Field(default=None, max_length=500)
    method: str = "risk_parity"
    assets: list[BasketAssetIn] = Field(min_length=1, max_length=64)
    params: dict = Field(default_factory=dict)
    latest_result: Optional[dict] = None


class BasketUpdateIn(BaseModel):
    """PATCH /api/baskets/{id}：改名 / 改描述 / 改参数。"""

    name: Optional[str] = Field(default=None, min_length=1, max_length=80)
    description: Optional[str] = Field(default=None, max_length=500)
    method: Optional[str] = None
    assets: Optional[list[BasketAssetIn]] = None
    params: Optional[dict] = None
    latest_result: Optional[dict] = None


class BasketCopyIn(BaseModel):
    name: Optional[str] = Field(default=None, max_length=80)
