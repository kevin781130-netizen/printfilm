"""Standalone launcher for the FILMPRINT Local Engine Controller (P2-05A).

Usage:
    E:\\FILMPRINT\\venv\\Scripts\\python.exe scripts/local_engine_controller.py ^
        --config E:\\FILMPRINT\\tmp\\engine_controller_config.json ^
        --host 127.0.0.1 --port 9100
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
_BACKEND_DIR = _REPO_ROOT / "backend"
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))
_SCRIPTS_DIR = _REPO_ROOT / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import uvicorn  # noqa: E402
from model_library import default_model_root, initialize as initialize_model_library  # noqa: E402

from app.services.engine_controller import (  # noqa: E402
    LocalEngineController,
    create_engine_controller_app,
    load_browse_roots_from_file,
    load_specs_from_file,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run FILMPRINT Local Engine Controller")
    parser.add_argument("--config", required=True, help="Path to JSON engine specs file")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=9100, help="Bind port (default: 9100)")
    parser.add_argument(
        "--model-root",
        type=Path,
        default=None,
        help="Model library root (defaults to FILMPRINT_MODEL_ROOT or ~/PrintFilm/models)",
    )
    parser.add_argument(
        "--token",
        default=os.environ.get("FILMPRINT_ENGINE_HOOK_TOKEN", ""),
        help="Optional bearer token (defaults to FILMPRINT_ENGINE_HOOK_TOKEN)",
    )
    parser.add_argument(
        "--browse-root",
        action="append",
        default=[],
        help=(
            "Directory the admin model manager may browse and reference (repeatable). "
            "Defaults to config 'browse_roots', else the top-level folders of configured model paths."
        ),
    )
    parser.add_argument(
        "--read-only-config",
        action="store_true",
        help="Apply admin engine updates in memory only; never rewrite the --config file",
    )
    args = parser.parse_args()

    try:
        model_root = (args.model_root or default_model_root()).expanduser().absolute()
        initialize_model_library(model_root)
    except (OSError, ValueError) as error:
        parser.error(f"Unable to initialize the FILMPRINT model library: {error}")
    print(f"FILMPRINT model library ready: {model_root}", flush=True)

    config_path = Path(args.config).absolute()
    specs = load_specs_from_file(config_path)
    roots = [*args.browse_root, *load_browse_roots_from_file(config_path)]
    if model_root not in [Path(r) for r in roots] and roots:
        roots.append(str(model_root))
    controller = LocalEngineController(
        specs,
        auth_token=args.token,
        config_path=None if args.read_only_config else config_path,
        browse_roots=roots or None,
    )
    print(
        f"FILMPRINT engine management: {'enabled' if args.token else 'disabled (no token)'}; "
        f"browse roots: {[str(r) for r in controller.browse_roots.roots]}",
        flush=True,
    )
    app = create_engine_controller_app(controller)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
