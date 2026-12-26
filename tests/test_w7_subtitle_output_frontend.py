"""VERA V1 入口（W7 字幕併入輸出層）：以 Python 驅動 node:test（mock 後端，CPU only）。

VERA V1 不接收 node runner 的 --test-cmd，故將 node 測試結果轉為 pytest 斷言：
node 任一失敗即本檔失敗；node 不在 PATH 時 fail-closed。
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NODE_TESTS = ["tests/outputLayerSubtitles.test.mjs", "tests/outputLayer.test.mjs"]


def test_w7_subtitle_output_node_tests_pass() -> None:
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
    assert passed and int(passed.group(1)) >= 21, summary[-2000:]
    assert "ℹ fail 0" in summary, summary[-2000:]
    assert "invalid subtitle mode or format fails closed" in summary, summary[-2000:]
