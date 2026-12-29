"""`--engine-root <dir>`: STEPForge engine repo root for the Python->Node e2e tests.

Same effect as setting FILMPRINT_ENGINE_ROOT; exists because VERA's sandboxed runner does not forward custom env vars.
Pass this directory (not a single file) on the pytest command line so the option is registered at startup.
"""
from __future__ import annotations

import os


def pytest_addoption(parser):
    parser.addoption("--engine-root", action="store", default=None,
                     help="engine repo root containing engines/engine_selector_cli.ts")


def pytest_configure(config):
    root = config.getoption("--engine-root", default=None)
    if root:
        os.environ["FILMPRINT_ENGINE_ROOT"] = root
