from types import SimpleNamespace

import pytest

from app.services.workflow_readiness import visible_state


@pytest.mark.parametrize("online,compat,missing,state,expected", [
    (True, "COMPATIBLE", None, "INFERENCE_VERIFIED", "INFERENCE_VERIFIED"),
    (True, "COMPATIBLE", None, "AVAILABLE", "AVAILABLE"),
    (True, "COMPATIBLE", None, "UNKNOWN", "UNKNOWN"),
    (False, "COMPATIBLE", None, "INFERENCE_VERIFIED", "UNKNOWN"),
    (True, "INCOMPATIBLE", None, "INFERENCE_VERIFIED", "UNKNOWN"),
    (True, "MISSING_DEPENDENCY", None, "INFERENCE_VERIFIED", "UNKNOWN"),
    *((True, "COMPATIBLE", k, "INFERENCE_VERIFIED", "UNKNOWN")
      for k in ("runtime_identity", "artifact_fp", "workflow_key", "workflow_sha")),
])
def test_current_status(online, compat, missing, state, expected):
    ctx = SimpleNamespace(runtime_identity="r", artifact_fp="a", workflow_key="w", workflow_sha="s")
    if missing:
        setattr(ctx, missing, None)
    assert visible_state(online, compat, ctx, {"state": state, "last_known": "INFERENCE_VERIFIED"}) == expected
