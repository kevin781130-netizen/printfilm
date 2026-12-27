"""H3 S1 model inventory catalog: 94 scanned entries, 93 unique sha256, path-free public view."""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path

import pytest

from app.printfilm_studio import h3_model_inventory as inv

DATA = Path(inv.__file__).with_name("h3_model_inventory.json")
ENTRY_KEYS = {"id", "source", "rel_path", "name", "kind", "size_bytes", "sha256", "duplicate_of"}


def _raw():
    return json.loads(DATA.read_text(encoding="utf-8"))


def test_data_file_is_pure_lf_utf8_without_bom():
    raw = DATA.read_bytes()
    assert b"\r" not in raw
    assert not raw.startswith(b"\xef\xbb\xbf")


def test_catalog_has_94_entries_and_93_unique_sha256():
    catalog = inv.load_h3_inventory()
    assert catalog["schema_version"] == 1
    assert catalog["entry_count"] == 94 == len(catalog["entries"])
    assert catalog["unique_sha256_count"] == 93 == len({e["sha256"] for e in catalog["entries"]})


def test_per_source_counts_and_total_size_are_pinned():
    entries = inv.load_h3_inventory()["entries"]
    by_source: dict[str, int] = {}
    for e in entries:
        by_source[e["source"]] = by_source.get(e["source"], 0) + 1
    assert by_source == {"ShuZhidaoyan": 78, "Minimax-H3-Image": 16}
    assert sum(e["size_bytes"] for e in entries) == 139522778947


def test_every_entry_has_complete_schema_and_valid_fields():
    for e in inv.load_h3_inventory()["entries"]:
        assert set(e) == ENTRY_KEYS
        assert re.fullmatch(r"[0-9a-f]{64}", e["sha256"])
        assert type(e["size_bytes"]) is int and e["size_bytes"] > 0
        assert re.fullmatch(r"h3s1-\d{3}", e["id"])
        assert e["name"] == e["rel_path"].rsplit("/", 1)[-1]
        assert e["source"] in {"ShuZhidaoyan", "Minimax-H3-Image"}
        assert e["kind"] and "/" not in e["kind"]
        rel = e["rel_path"]
        assert not rel.startswith("/") and "\\" not in rel and ":" not in rel and ".." not in rel.split("/")


def test_ids_are_unique_and_sequential():
    ids = [e["id"] for e in inv.load_h3_inventory()["entries"]]
    assert ids == [f"h3s1-{i:03d}" for i in range(1, 95)]


def test_exactly_one_duplicate_clip_l_counted_once():
    entries = inv.load_h3_inventory()["entries"]
    dups = [e for e in entries if e["duplicate_of"] is not None]
    assert len(dups) == 1
    dup = dups[0]
    first = next(e for e in entries if e["id"] == dup["duplicate_of"])
    assert first["sha256"] == dup["sha256"] and first["size_bytes"] == dup["size_bytes"]
    assert first["name"] == dup["name"] == "clip_l.safetensors"
    assert first["id"] < dup["id"]
    assert first["duplicate_of"] is None
    assert sum(1 for e in entries if e["duplicate_of"] is None) == 93


def test_public_view_is_path_free_and_complete():
    pub = inv.public_h3_inventory()
    assert pub["entry_count"] == 94 and pub["unique_sha256_count"] == 93
    assert len(pub["entries"]) == 94
    blob = json.dumps(pub)
    assert "rel_path" not in blob
    assert "/" not in blob and "\\\\" not in blob
    for e in pub["entries"]:
        assert set(e) == {"id", "source", "name", "kind", "size_bytes", "sha256", "duplicate_of"}


def _write(tmp_path, doc):
    p = tmp_path / "inv.json"
    p.write_text(json.dumps(doc), encoding="utf-8")
    return p


@pytest.fixture
def doc():
    return copy.deepcopy(_raw())


def test_loader_accepts_pristine_copy(tmp_path, doc):
    assert inv.load_h3_inventory(_write(tmp_path, doc))["entry_count"] == 94


@pytest.mark.parametrize("mutate", [
    lambda d: d["entries"].pop(),
    lambda d: d.__setitem__("entry_count", 95),
    lambda d: d.__setitem__("unique_sha256_count", 94),
    lambda d: d["entries"][0].__setitem__("sha256", d["entries"][0]["sha256"].upper()),
    lambda d: d["entries"][0].__setitem__("sha256", "abc"),
    lambda d: d["entries"][0].__setitem__("size_bytes", True),
    lambda d: d["entries"][0].__setitem__("size_bytes", 0),
    lambda d: d["entries"][0].__setitem__("rel_path", "/abs/x.safetensors"),
    lambda d: d["entries"][0].__setitem__("rel_path", "a/../b.safetensors"),
    lambda d: d["entries"][0].__setitem__("name", "other.safetensors"),
    lambda d: d["entries"][1].__setitem__("id", d["entries"][0]["id"]),
    lambda d: d["entries"][0].__setitem__("extra", 1),
    lambda d: d["entries"][0].pop("kind"),
    lambda d: d["entries"][0].__setitem__("duplicate_of", "h3s1-999"),
    lambda d: d["entries"][2].__setitem__("sha256", d["entries"][3]["sha256"]),
    lambda d: d.__setitem__("schema_version", 2),
], ids=["drop", "count95", "unique94", "upper-sha", "short-sha", "bool-size", "zero-size", "abs-path",
        "dotdot", "name-mismatch", "dup-id", "extra-key", "missing-key", "bad-dupref", "undeclared-dup", "schema2"])
def test_loader_fails_closed_on_tampering(tmp_path, doc, mutate):
    mutate(doc)
    with pytest.raises(inv.InventoryError):
        inv.load_h3_inventory(_write(tmp_path, doc))


def test_loader_rejects_non_object_and_bad_json(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("[1,2", encoding="utf-8")
    with pytest.raises(inv.InventoryError):
        inv.load_h3_inventory(bad)
    with pytest.raises(inv.InventoryError):
        inv.load_h3_inventory(_write(tmp_path, [1]))
    with pytest.raises(inv.InventoryError):
        inv.load_h3_inventory(tmp_path / "missing.json")


@pytest.mark.parametrize(("key", "shadow"), [
    ("schema_version", "2"), ("entry_count", "94"), ("sha256", '"shadow"'),
])
def test_loader_rejects_duplicate_json_keys(tmp_path, key, shadow):
    text = DATA.read_text(encoding="utf-8")
    token = json.dumps(key) + ":"
    path = tmp_path / "inventory.json"
    path.write_text(text.replace(token, f"{token} {shadow}, {token}", 1), encoding="utf-8")
    with pytest.raises(inv.InventoryError, match="duplicate inventory JSON key"):
        inv.load_h3_inventory(path)


@pytest.mark.parametrize(("kind", "directory"), [
    ("loras", "ComfyUI/models/diffusion_models"),
    ("text_encoders", "app/comfyui/ComfyUI/models/loras"),
    ("loras", "other/models/loras"),
    ("unlisted", "ComfyUI/models/unlisted"),
    ("models-root", "ComfyUI/models/models-root"),
    ("local_llm", "ComfyUI/models/local_llm"),
])
def test_loader_requires_catalog_kind_directory(tmp_path, doc, kind, directory):
    entry = doc["entries"][0]
    entry["kind"] = kind
    entry["rel_path"] = f"{directory}/{entry['name']}"
    with pytest.raises(inv.InventoryError, match="kind does not match rel_path"):
        inv.load_h3_inventory(_write(tmp_path, doc))
