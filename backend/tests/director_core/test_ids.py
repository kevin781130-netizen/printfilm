"""KNIFE 01-C：統一 ID 規範測試。"""
from __future__ import annotations

import re

import pytest

from app.director_core import ids

TYPES = ["project", "series", "episode", "scene", "sequence", "shot", "character", "asset", "job", "revision"]


def test_exactly_ten_types():
    assert list(ids.ID_TYPES) == TYPES


@pytest.mark.parametrize("t", TYPES)
def test_new_id_format_and_validity(t):
    v = ids.new_id(t)
    assert re.fullmatch(rf"{t}_[0-9a-f]{{32}}", v)
    assert ids.is_valid(v) and ids.is_valid(v, t)
    other = "asset" if t != "asset" else "shot"
    assert not ids.is_valid(v, other)
    assert ids.parse(v) == {"kind": "new", "type": t, "hex": v.split("_")[1], "raw": v}


def test_new_ids_are_unique():
    assert len({ids.new_id("shot") for _ in range(500)}) == 500


def test_new_id_rejects_unknown_type():
    for bad in ("", "Shot", "scene2", "video", None):
        with pytest.raises(ids.IDError):
            ids.new_id(bad)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad", [None, "", 5, "shot_", "shot_" + "a" * 31, "shot_" + "A" * 32, "shot_" + "g" * 32,
                                 "video_" + "a" * 32, "shot-" + "a" * 32, "legacy:shots:", "legacy:shots:-1",
                                 "legacy:shots:01", "legacy:sh ots:1", "legacy:shots:1:2"])
def test_invalid_ids(bad):
    assert not ids.is_valid(bad)
    with pytest.raises(ids.IDError):
        ids.parse(bad)  # type: ignore[arg-type]


def test_legacy_roundtrip_and_stability():
    w = ids.wrap_legacy("shots", 12)
    assert w == "legacy:shots:12" == ids.wrap_legacy("shots", 12)  # 與 K01-B adapters.legacy_id 格式一致
    p = ids.parse(w)
    assert p == {"kind": "legacy", "table": "shots", "id": 12, "raw": w}
    assert ids.wrap_legacy(p["table"], p["id"]) == w
    assert ids.is_valid(w) and not ids.is_valid(w, "shot")
    assert ids.wrap_legacy("drama_episode_fragments", "7") == "legacy:drama_episode_fragments:7"
    assert ids.parse("legacy:shots:0")["id"] == 0


def test_wrap_legacy_rejects_bad_input():
    for table, pk in (("sh ots", 1), ("", 1), ("shots", -1), ("shots", "x"), ("shots", None), (5, 1)):
        with pytest.raises(ids.IDError):
            ids.wrap_legacy(table, pk)


def test_existing_character_hex_is_accepted_unchanged():
    h = "0123456789abcdef" * 2
    assert ids.is_valid(h) and ids.is_valid(h, "character") and not ids.is_valid(h, "shot")
    assert ids.parse(h) == {"kind": "legacy_hex", "type": "character", "hex": h, "raw": h}


@pytest.mark.parametrize("bad", ["shot_" + "a" * 32 + "\n", "legacy:shots:1\n", ("a" * 32) + "\n"])
def test_trailing_newline_is_not_valid(bad):
    assert not ids.is_valid(bad)
    with pytest.raises(ids.IDError):
        ids.parse(bad)
