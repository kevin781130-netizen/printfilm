"""IdentityQcService 單元測試：PASS/RETRY/BLOCK、重抽限次、重錨策略、缺檔 fail-closed。"""
from __future__ import annotations

from app.services.identity_qc_service import IdentityQcService


def _svc(face: float, costume: float):
    return IdentityQcService(scorer=lambda ref, cand: (face, costume))


def test_high_score_pass():
    result = _svc(0.95, 0.90).evaluate_identity("ref.png", "cand.png")
    assert result.verdict == "PASS"
    assert result.passed == "green"
    assert result.face_score == 0.95
    assert result.costume_score == 0.90


def test_low_face_retries():
    result = _svc(0.50, 0.90).evaluate_identity("ref.png", "cand.png")
    assert result.verdict == "RETRY"
    assert result.passed == "yellow"


def test_both_low_block():
    result = _svc(0.30, 0.30).evaluate_identity("ref.png", "cand.png")
    assert result.verdict == "BLOCK"
    assert result.passed == "red"


def test_should_retry_below_limit():
    svc = IdentityQcService()
    result = svc.evaluate_identity("r.png", "c.png", scorer=lambda a, b: (0.30, 0.30))
    assert svc.should_retry(0, 3, result) is True
    assert svc.should_retry(1, 3, result) is True
    assert svc.should_retry(2, 3, result) is True


def test_should_retry_at_limit_block():
    svc = IdentityQcService()
    result = svc.evaluate_identity("r.png", "c.png", scorer=lambda a, b: (0.30, 0.30))
    assert svc.should_retry(3, 3, result) is False


def test_should_retry_pass_false():
    svc = IdentityQcService()
    result = svc.evaluate_identity("r.png", "c.png", scorer=lambda a, b: (0.95, 0.90))
    assert svc.should_retry(0, 3, result) is False


def test_should_retry_none_false():
    svc = IdentityQcService()
    assert svc.should_retry(0, 3, None) is False


def test_needs_reanchor_scene_change():
    svc = IdentityQcService()
    assert svc.needs_reanchor(5, scene_changed=True) is True


def test_needs_reanchor_every_n():
    svc = IdentityQcService()
    assert svc.needs_reanchor(4) is True
    assert svc.needs_reanchor(8) is True
    assert svc.needs_reanchor(3) is False
    assert svc.needs_reanchor(0) is False


def test_needs_reanchor_custom_n():
    svc = IdentityQcService()
    assert svc.needs_reanchor(6, reanchor_every_n=3) is True
    assert svc.needs_reanchor(5, reanchor_every_n=3) is False


def test_missing_file_fail_closed():
    result = IdentityQcService().evaluate_identity("", "cand.png")
    assert result.verdict == "BLOCK"
    assert result.passed == "red"
    assert result.face_score == 0.0
    assert result.costume_score == 0.0
