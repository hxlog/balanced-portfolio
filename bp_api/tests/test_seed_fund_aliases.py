"""scripts/seed_fund_aliases.py：确定性前缀别名规则（纯函数，不触库）。"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_SPEC = importlib.util.spec_from_file_location(
    "seed_fund_aliases", ROOT / "scripts" / "seed_fund_aliases.py"
)
sfa = importlib.util.module_from_spec(_SPEC)
sys.modules["seed_fund_aliases"] = sfa
_SPEC.loader.exec_module(sfa)  # type: ignore[union-attr]


def test_plan_aliases_maps_prefixed_codes_only_when_master_has_bare() -> None:
    aliases, unmatched = sfa.plan_aliases(
        ["SH560780", "SZ159327", "SH999999", "000300", "SH560780"], {"560780", "159327"}
    )
    assert aliases == [("SH560780", "560780"), ("SZ159327", "159327")]
    assert unmatched == ["000300", "SH999999"]
