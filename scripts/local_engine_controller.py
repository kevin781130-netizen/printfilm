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
    load_log_roots_from_file,
    load_specs_from_file,
    load_trusted_runtimes_from_file,
)


def resolve_cli_log_roots(
    cli_log_roots: list[str] | None,
    file_log_roots: list[str] | None,
) -> list[str] | None:
    """合併 CLI --log-root 與設定檔 log_roots，保留 None（未設定）與 []（明確停用）的精確語意。"""
    if cli_log_roots is not None:
        return [*cli_log_roots, *(file_log_roots or [])]
    return file_log_roots


def build_parser() -> argparse.ArgumentParser:
    """命令列參數定義（獨立出來，讓測試能以真實參數解析流程初始化 Controller）。"""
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
        "--log-root",
        action="append",
        default=None,
        help=(
            "Directory where engine runtime log files may be written (repeatable). "
            "Defaults to config 'log_roots'; never falls back to browse/model roots."
        ),
    )
    parser.add_argument(
        "--read-only-config",
        action="store_true",
        help="Apply admin engine updates in memory only; never rewrite the --config file",
    )
    return parser


def build_controller(args: argparse.Namespace, model_root: Path) -> LocalEngineController:
    """依命令列參數與設定檔建立 Controller。

    log_roots 語意與 API 一致：未設定（None）與明確 []（停用）都不允許寫入任何新日誌目錄，
    絕不退回 browse／模型目錄；唯一例外是本機設定檔中既有、且通過檔案類型檢查的單一日誌檔。
    設定值非法時拋出 ValueError（由 main 轉成命令列錯誤，fail closed）。
    """
    config_path = Path(args.config).absolute()
    specs = load_specs_from_file(config_path)
    roots = [*args.browse_root, *load_browse_roots_from_file(config_path)]
    if model_root not in [Path(r) for r in roots] and roots:
        roots.append(str(model_root))
    file_log_roots = load_log_roots_from_file(config_path)
    effective_log_roots = resolve_cli_log_roots(args.log_root, file_log_roots)
    return LocalEngineController(
        specs,
        auth_token=args.token,
        config_path=None if args.read_only_config else config_path,
        browse_roots=roots or None,
        log_roots=effective_log_roots,
        trusted_runtimes=load_trusted_runtimes_from_file(config_path),
    )


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    try:
        model_root = (args.model_root or default_model_root()).expanduser().absolute()
        initialize_model_library(model_root)
    except (OSError, ValueError) as error:
        parser.error(f"Unable to initialize the FILMPRINT model library: {error}")
    print(f"FILMPRINT model library ready: {model_root}", flush=True)

    try:
        controller = build_controller(args, model_root)
    except ValueError as error:
        parser.error(f"Invalid engine controller configuration: {error}")
    print(
        f"FILMPRINT engine management: {'enabled' if args.token else 'disabled (no token)'}; "
        f"browse roots: {[str(r) for r in controller.browse_roots.roots]}; "
        f"log roots ({controller.log_roots_mode}): {[str(r) for r in controller.log_roots.roots]}; "
        f"trusted runtimes: {sorted(controller.trusted_runtimes)}",
        flush=True,
    )
    app = create_engine_controller_app(controller)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
