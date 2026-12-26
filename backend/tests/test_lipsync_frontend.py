"""VERA V1 入口：以 Python 驅動 node:test 的 S-x3 Lipsync 觸發面狀態機測試（mock 後端，CPU only）。

VERA V1 patch 不接收 node runner 的 --test-cmd，故本檔將 node 測試的執行結果
轉化為 pytest 斷言：node 測試任一失敗即本檔失敗；node 不在 PATH 時 fail-closed。
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]  # backend/tests/ → repo root


def test_lipsync_frontend_node_tests_pass() -> None:
    node = shutil.which("node")
    assert node, "node executable not found on PATH"
    result = subprocess.run(
        [node, "--experimental-strip-types", "--test", "tests/lipsyncPanel.test.mjs"],
        cwd=ROOT / "frontend",
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    summary = result.stdout + result.stderr
    assert result.returncode == 0, summary[-2000:]
    match = re.search(r"ℹ pass (\d+)", summary)
    assert match and int(match.group(1)) >= 8, summary[-2000:]
    assert "ℹ fail 0" in summary, summary[-2000:]