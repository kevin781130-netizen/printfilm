"""Runs the Python->Node e2e contract tests with the engine repo root given explicitly.

Usage: python -B tests/run_node_e2e.py <engine-repo-root>
Exists because VERA's sandboxed test runner does not forward custom environment variables.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

if len(sys.argv) != 2 or not (Path(sys.argv[1]) / "engines" / "engine_selector_cli.ts").is_file():
    sys.exit("usage: run_node_e2e.py <engine-repo-root containing engines/engine_selector_cli.ts>")
os.environ["FILMPRINT_ENGINE_ROOT"] = sys.argv[1]
here = Path(__file__).resolve().parent
sys.exit(pytest.main(["-p", "no:cacheprovider", "-q", str(here / "test_engine_selector_node_e2e.py"),
                      str(here / "test_engine_selector_client.py")]))
