import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "app" / "printfilm_studio"


def test_single_library_registration():
    handlers = []
    for path in ROOT.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "get"
                    and getattr(node.func.value, "id", "") == "router" and node.args
                    and getattr(node.args[0], "value", "") == "/model-library"):
                handlers.append(path.name)
    assert handlers == ["model_library_routes.py"]


def test_stage_prioritizes_persisted_status():
    from app.services.studio_task_stage import generation_stage
    for state in ("failed", "cancelled", "succeeded", "cancel_requested"):
        assert generation_stage(state, "queued") == state
        assert generation_stage(state, "transferring") == state
    assert generation_stage("pending", "transferring") == "queued"
    assert generation_stage("running", "transferring") == "transferring"
