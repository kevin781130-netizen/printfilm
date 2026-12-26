from __future__ import annotations

from app.services.shot_identity_service import ShotIdentityService


def _lib():
    return {
        "c1": {"name": "阿明", "image_path": "refs/aming.png", "aliases": "小明,阿明哥"},
        "c2": {"name": "小美", "image_path": "refs/xiaomei.png", "aliases": "美女"},
        "c3": {"name": "老王", "image_path": "", "aliases": []},  # 缺圖
        "c4": {"name": "李四", "image_path": "refs/lisi.png", "aliases": ""},
    }


def _proj():
    return {"character_library": _lib()}


def test_single_subject_by_name():
    r = ShotIdentityService().resolve(_proj(), {"narration": "阿明走進咖啡廳。"})
    assert [ref.name for ref in r.refs] == ["阿明"]
    assert r.missing_character_ids == []


def test_multi_subject_tokens():
    r = ShotIdentityService().resolve(_proj(), {"title": "<Subject 1> 與 <Subject 2> 碰面。"})
    assert [ref.name for ref in r.refs] == ["阿明", "小美"]


def test_deduplication():
    r = ShotIdentityService().resolve(_proj(), {"narration": "阿明看到阿明，阿明笑了。"})
    assert [ref.name for ref in r.refs] == ["阿明"]


def test_alias_match():
    r = ShotIdentityService().resolve(_proj(), {"narration": "小明在喊美女。"})
    assert [ref.name for ref in r.refs] == ["阿明", "小美"]


def test_exceeds_max_truncates():
    svc = ShotIdentityService(max_ref_images=3)
    r = svc.resolve(_proj(), {"title": "<Subject 1> <Subject 2> <Subject 3> <Subject 4> 聚會。"})
    assert len(r.refs) == 3
    assert [ref.name for ref in r.refs] == ["阿明", "小美", "李四"]


def test_missing_character_image():
    r = ShotIdentityService().resolve(_proj(), {"narration": "老王出現了。"})
    assert r.refs == []
    assert r.missing_character_ids == ["c3"]


def test_missing_with_valid_mixed():
    r = ShotIdentityService().resolve(_proj(), {"narration": "阿明和老王一起。"})
    assert [ref.name for ref in r.refs] == ["阿明"]
    assert r.missing_character_ids == ["c3"]


def test_empty_when_no_subject():
    r = ShotIdentityService().resolve(_proj(), {"narration": "風景很美。"})
    assert r.refs == []
    assert r.missing_character_ids == []
