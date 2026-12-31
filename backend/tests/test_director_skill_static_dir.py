"""W4350：自訂 director_skills 目錄（backend/static/director_skills）已包含 updream 技能。"""
from __future__ import annotations

from app.services import director_skill as ds


def test_default_custom_dir_lists_builtin_plus_updream_skills():
    st = ds.get_active_skill()
    names = [item["name"] for item in st["available"]]
    assert ds.DEFAULT_SKILL_NAME in names  # 內建恆可用
    for n in (
        "updream_cut_rules_selfcheck_skill.md",
        "updream_staging_first_skill.md",
        "updream_strict_timecode_skill.md",
    ):
        assert n in names, n
    # 預設仍為內建（未改 active）
    assert st["active_name"] == ds.DEFAULT_SKILL_NAME and st["is_default"] is True
