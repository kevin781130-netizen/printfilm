"""H3 S2 P3-2-A: append-only writer for the operator rating-decisions JSONL (fail-closed, first write wins)."""
from __future__ import annotations

import json
import os
import threading

import pytest

from app.printfilm_studio import h3_model_inventory as inv
from app.services import h3_rating_decisions as w
from app.services.comfyui import dispatch
from app.services.comfyui.dispatch import h3_lora_gate

ENV = "FILMPRINT_H3_RATING_DECISIONS"
SWAP, SWAP_ID = "h3_character_swap_v1.5.safetensors", "h3s1-008"
COMBAT_ID = "h3s1-058"


def _sha(lora_id):
    return next((e["sha256"] for e in inv.load_h3_inventory()["entries"] if e["id"] == lora_id), "0" * 64)


@pytest.fixture
def path(tmp_path, monkeypatch):
    p = tmp_path / "decisions.jsonl"
    monkeypatch.setenv(ENV, str(p))
    return p


def rec(lora_id=SWAP_ID, **over):
    kw = dict(lora_id=lora_id, sha256=_sha(lora_id), content_rating="nsfw", rating_decision_id="dec-001")
    kw.update(over)
    return w.record_rating_decision(**kw)


def lines(p):
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


def code(fn):
    with pytest.raises(w.RatingDecisionError) as e:
        fn()
    return e.value.code


def test_valid_record_is_appended_with_the_full_schema(path):
    out = rec()
    assert lines(path) == [out]
    assert set(out) == {"id", "sha256", "content_rating", "decided_at", "confirmer", "rating_source", "rating_decision_id"}
    assert out["confirmer"] == "user" and out["rating_source"] == "operator_review"
    assert out["id"] == SWAP_ID and out["sha256"] == _sha(SWAP_ID) and out["content_rating"] == "nsfw"
    assert out["decided_at"].endswith("Z") and len(out["decided_at"]) == 20


@pytest.mark.parametrize("rating", ["general", "sensitive", "nsfw"])
def test_each_allowed_rating_is_accepted(path, rating):
    assert rec(content_rating=rating)["content_rating"] == rating


@pytest.mark.parametrize("rating", ["whatever", "", " ", None, 0, True, [], "NSFW", "General", " nsfw", "restricted"])
def test_rating_outside_the_enumeration_is_refused_and_nothing_is_written(path, rating):
    assert code(lambda: rec(content_rating=rating)) == "LORA_RATING_INVALID"
    assert not path.exists()


def test_env_unset_or_blank_refuses_to_write_anywhere(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for value in (None, "", "   "):
        if value is None:
            monkeypatch.delenv(ENV, raising=False)
        else:
            monkeypatch.setenv(ENV, value)
        assert code(lambda: rec()) == "LORA_DECISIONS_PATH_UNSET"
    assert list(tmp_path.iterdir()) == []


def test_sha_must_match_the_inventory_for_that_id(path):
    assert code(lambda: rec(sha256="ab" * 32)) == "LORA_SHA_MISMATCH"
    assert code(lambda: rec(sha256=_sha(COMBAT_ID))) == "LORA_SHA_MISMATCH"       # another LoRA's sha
    for bad in (None, "", "abc", _sha(SWAP_ID).upper(), _sha(SWAP_ID) + "0", 5, [_sha(SWAP_ID)]):
        assert code(lambda: rec(sha256=bad)) == "LORA_SHA_MISMATCH", bad
    assert not path.exists()


def test_unregistered_or_non_lora_id_is_refused(path):
    assert code(lambda: rec(lora_id="nope", sha256=_sha(SWAP_ID))) == "LORA_NOT_REGISTERED"
    non_lora = next(e for e in inv.load_h3_inventory()["entries"] if e["kind"] != "loras")
    assert code(lambda: rec(lora_id=non_lora["id"], sha256=non_lora["sha256"])) == "LORA_NOT_REGISTERED"
    for bad in (None, 5, ["h3s1-008"], ""):
        assert code(lambda: rec(lora_id=bad)) == "LORA_NOT_REGISTERED", bad
    assert not path.exists()


@pytest.mark.parametrize("field,bad", [
    ("rating_decision_id", ""), ("rating_decision_id", "  "), ("rating_decision_id", None), ("rating_decision_id", 7),
    ("rating_source", ""), ("rating_source", None), ("rating_source", 3),
    ("decided_at", "yesterday"), ("decided_at", "2026-12-28"), ("decided_at", "2026-12-28T05:00:00+08:00"),
    ("decided_at", "2026-13-40T99:00:00Z"), ("decided_at", 5), ("decided_at", ""),
])
def test_other_fields_are_validated(path, field, bad):
    assert code(lambda: rec(**{field: bad})) == "LORA_FIELD_INVALID"
    assert not path.exists()


def test_explicit_utc_timestamp_and_source_are_kept(path):
    out = rec(decided_at="2026-12-28T05:00:00Z", rating_source="operator_review")
    assert out["decided_at"] == "2026-12-28T05:00:00Z"


def test_duplicate_id_first_write_wins_and_file_is_untouched(path):
    rec(content_rating="general", rating_decision_id="first")
    before = path.read_bytes()
    assert code(lambda: rec(content_rating="nsfw", rating_decision_id="second")) == "LORA_DUPLICATE_ID"
    assert path.read_bytes() == before
    assert lines(path)[0]["content_rating"] == "general"
    rec(COMBAT_ID)                                      # other ids are still writable
    assert [r["id"] for r in lines(path)] == [SWAP_ID, COMBAT_ID]


def test_bad_lines_are_skipped_but_never_allow_a_duplicate(path):
    path.write_text("not json\n" + json.dumps({"id": SWAP_ID, "content_rating": "whatever"}) + "\n[1]\n", encoding="utf-8")
    assert code(lambda: rec()) == "LORA_DUPLICATE_ID"                 # an invalid record for the same id still blocks
    path.write_text('{"id": "%s", broken json\n' % SWAP_ID, encoding="utf-8")
    assert code(lambda: rec()) == "LORA_DUPLICATE_ID"                 # even an unparsable line that names the id
    path.write_text("garbage line with no id\n", encoding="utf-8")
    assert rec(COMBAT_ID)["id"] == COMBAT_ID                          # unrelated garbage does not block other ids
    assert path.read_text(encoding="utf-8").splitlines()[0] == "garbage line with no id"


def test_missing_trailing_newline_does_not_glue_records_together(path):
    path.write_text('{"truncated": tr', encoding="utf-8")
    rec()
    last = path.read_text(encoding="utf-8").splitlines()[-1]
    assert json.loads(last)["id"] == SWAP_ID


def test_append_only_existing_bytes_are_preserved(path):
    path.write_bytes(b'{"x": 1}\n')
    rec()
    assert path.read_bytes().startswith(b'{"x": 1}\n')


def test_write_failures_raise_and_are_not_swallowed(tmp_path, monkeypatch):
    monkeypatch.setenv(ENV, str(tmp_path))                        # a directory
    assert code(lambda: rec()) == "LORA_DECISIONS_WRITE_FAILED"
    monkeypatch.setenv(ENV, str(tmp_path / "missing_dir" / "d.jsonl"))
    assert code(lambda: rec()) == "LORA_DECISIONS_WRITE_FAILED"
    assert not (tmp_path / "missing_dir").exists()                # no directory is created behind the operator's back


def test_unreadable_existing_file_refuses_instead_of_assuming_empty(path, monkeypatch):
    path.write_bytes(b"\xff\xfe\x00 not utf-8 \x80\n")
    # undecodable bytes are tolerated line-wise (bad line) -> still writable for an id they do not name
    assert rec()["id"] == SWAP_ID
    real = w.Path.read_bytes

    def boom(self):
        raise PermissionError("denied")

    monkeypatch.setattr(w.Path, "read_bytes", boom)
    assert code(lambda: rec(COMBAT_ID)) == "LORA_DECISIONS_WRITE_FAILED"
    monkeypatch.setattr(w.Path, "read_bytes", real)


def test_concurrent_writers_for_one_id_produce_exactly_one_record(path, monkeypatch):
    import time
    real = w._existing_text

    def slow(p):
        text = real(p)
        time.sleep(0.05)          # widen the scan->append window so an unlocked implementation races
        return text

    monkeypatch.setattr(w, "_existing_text", slow)
    results = []

    def go(n):
        try:
            rec(rating_decision_id=f"d{n}")
            results.append("ok")
        except w.RatingDecisionError as e:
            results.append(e.code)

    threads = [threading.Thread(target=go, args=(i,)) for i in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results.count("ok") == 1 and results.count("LORA_DUPLICATE_ID") == 7
    assert len(lines(path)) == 1


def test_written_record_is_accepted_by_the_gate_reader(path, monkeypatch):
    by_id = {e["id"]: e["sha256"] for e in inv.load_h3_inventory()["entries"]}
    monkeypatch.setattr(dispatch, "resolve_loaded_lora_sha256", lambda ids: {i: by_id.get(i) for i in ids})
    assert h3_lora_gate([SWAP], allow_restricted=True, restricted_ack_ids=[SWAP_ID]).startswith("LORA_ACK_MISSING")
    rec()
    assert h3_lora_gate([SWAP], allow_restricted=True, restricted_ack_ids=[SWAP_ID]) is None


def test_confirmer_is_not_a_caller_choice(path):
    with pytest.raises(TypeError):
        w.record_rating_decision(lora_id=SWAP_ID, sha256=_sha(SWAP_ID), content_rating="nsfw",
                                 rating_decision_id="d", confirmer="model")
    assert not path.exists()
