"""VERA V1 入口（H3-3 對白／連戲）：以 Python 驅動 node:test（純函式／原始碼守衛，CPU only）。

node 任一失敗即本檔失敗；node 不在 PATH 時 fail-closed。
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NODE_TESTS = [
    "tests/dialogue.test.mjs",
    "tests/sixSection.test.mjs",
    "tests/shotGrammar.test.mjs",
]


def test_h3_3_dialogue_node_tests_pass() -> None:
    node = shutil.which("node")
    assert node, "node executable not found on PATH"
    result = subprocess.run(
        [node, "--experimental-strip-types", "--test", *NODE_TESTS],
        cwd=ROOT / "frontend",
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
        check=False,
    )
    summary = result.stdout + result.stderr
    assert result.returncode == 0, summary[-2000:]
    passed = re.search(r"ℹ pass (\d+)", summary)
    assert passed and int(passed.group(1)) >= 20, summary[-2000:]
    assert "ℹ fail 0" in summary, summary[-2000:]
    assert "parseDialogue：ready 才放行；缺／損壞 fail-closed" in summary, summary[-2000:]
