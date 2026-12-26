# -*- coding: utf-8 -*-
"""FILMPRINT L5 Phase 5｜L1–L4 乾跑驗證腳本（純 Python stdlib）。

重錨：ComfyUI 審計報告 <AI_ROOT>/tmp\\COMFYUI_INTEGRATION_AUDIT.md §3.1／§3.2。
本腳本**不啟動 ComfyUI、不碰 GPU、不寫任何模型檔**——只做：
  A) K11 director_modes generation profile 載入 9 支 workflow JSON 並解析；
  B) comfyui_runtime.yaml 的 SZD runtime 路徑與 MH3 輕量模型路徑指向 E 槽實物核對；
  C) gpu_mutex.py 互斥契約（<AI_ROOT>/orca-dispatch\\gpu_mutex.py＋<AI_ROOT>/cache\\gpu.lock）
     可 import 與語法檢查（compile，不執行鎖操作）。

出口碼：0＝全部通過；1＝任一項失敗。輸出為结构化文字報告（stdout）。
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
from typing import Any, Dict, List, Tuple

_HERE = os.path.dirname(os.path.abspath(__file__))
_TEMPLATES_DIR = os.path.join(_HERE, "templates", "comfyui_workflows")
_PROFILES_PY = os.path.join(_HERE, "profiles.py")
_CONFIG_INIT = os.path.join(_HERE, "config", "__init__.py")
_YAML_PATH = os.path.join(_HERE, "config", "comfyui_runtime.yaml")
_GPU_MUTEX_CFG = "${FP_AI_ROOT}/orca-dispatch/gpu_mutex.py"  # 設定檔中的原樣值
_GPU_LOCK_CFG = "${FP_AI_ROOT}/cache/gpu.lock"
_GPU_MUTEX_PY = os.path.expandvars(_GPU_MUTEX_CFG)
_GPU_LOCK = os.path.expandvars(_GPU_LOCK_CFG)

EXPECTED_WORKFLOWS = (
    "minimax-h3-image-pdmd-6step-t2i.json",
    "MiniMax-H3-Image-Image-Edit-1.json",
    "MiniMax-H3-Image-Image-Edit-2.json",
    "minimax-h3-image-character-swap.json",
    "qwen-image-2.1-t2i.json",
    "qwen-image-2.1-inpaint-1.json",
    "qwen-image-2.1-inpaint-2.json",
    "qwen-image-2.1-headswap.json",
    "qwen-image-2.1-bodyswap.json",
)


def _load_module(name: str, path: str):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load module from {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def check_a_workflows(results: List[Tuple[str, bool, str]]) -> bool:
    """A) K11 generation profile ＋ 9 支 workflow JSON 載入解析。"""
    ok = True
    # A1: K11 profile 契約（6 模式、generation_profiles 非空 mapping）
    try:
        profiles = _load_module("_fp_profiles", _PROFILES_PY)
        registry = profiles.default_registry()
        mode_ids = registry.list_modes()
        if len(mode_ids) != 6:
            results.append(("A1.k11_registry", False, f"期望 6 模式，實得 {len(mode_ids)}"))
            ok = False
        else:
            for mid in mode_ids:
                prof = registry.get(mid)
                gen = prof.generation_profiles
                if not isinstance(gen, dict) or not gen:
                    results.append(("A1.k11_registry", False,
                                    f"{mid} generation_profiles 非法"))
                    ok = False
            results.append(("A1.k11_registry", ok,
                            f"6 模式全載入，generation_profiles 全非空：{', '.join(mode_ids)}"))
    except Exception as exc:  # fail-closed：任何例外即 FAIL 且如实记录
        results.append(("A1.k11_registry", False, f"EXCEPTION {type(exc).__name__}: {exc}"))
        ok = False

    # A2: 9 支 workflow JSON 逐一載入解析（经 generation profile 同目錄模板库）
    for name in EXPECTED_WORKFLOWS:
        path = os.path.join(_TEMPLATES_DIR, name)
        if not os.path.isfile(path):
            results.append((f"A2.{name}", False, "檔案不存在"))
            ok = False
            continue
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if not isinstance(data, dict):
                results.append((f"A2.{name}", False, f"頂層非 mapping（{type(data).__name__}）"))
                ok = False
                continue
            if "nodes" in data:  # UI 格式
                n_nodes = len(data.get("nodes") or [])
                n_links = len(data.get("links") or [])
                fmt = f"UI格式 nodes={n_nodes} links={n_links}"
            else:  # API 格式：node_id -> {class_type,...}
                n_nodes = len(data)
                fmt = f"API格式 nodes={n_nodes}"
            if n_nodes == 0:
                results.append((f"A2.{name}", False, "節點數為 0（空 workflow）"))
                ok = False
            else:
                size = os.path.getsize(path)
                results.append((f"A2.{name}", True, f"LOADED {fmt} size={size}B"))
        except json.JSONDecodeError as exc:
            results.append((f"A2.{name}", False, f"JSON_PARSE_FAILED {exc}"))
            ok = False
        except Exception as exc:
            results.append((f"A2.{name}", False, f"EXCEPTION {type(exc).__name__}: {exc}"))
            ok = False
    return ok


def check_b_paths(results: List[Tuple[str, bool, str]]) -> bool:
    """B) comfyui_runtime.yaml 路徑引用核對（只查存在性，不讀模型內容）。"""
    ok = True
    try:
        cfg_mod = _load_module("_fp_config", _CONFIG_INIT)
        cfg = cfg_mod.load_runtime_config(_YAML_PATH)
    except Exception as exc:
        results.append(("B0.yaml_load", False, f"EXCEPTION {type(exc).__name__}: {exc}"))
        return False
    results.append(("B0.yaml_load", True,
                    f"LOAD_OK schema_version={cfg.get('schema_version')}"))

    # B1: SZD runtime 关键路径
    runtime = cfg.get("runtime") or {}
    rt_keys = ("root", "comfyui_dir", "python_embedded", "ffmpeg_dir", "custom_nodes_dir")
    for key in rt_keys:
        p = runtime.get(key)
        if not p or not os.path.exists(p):
            results.append((f"B1.runtime.{key}", False, f"路徑不存在：{p!r}"))
            ok = False
        else:
            results.append((f"B1.runtime.{key}", True, f"EXISTS {p}"))

    # B2: SZD 模型 entries
    models = cfg.get("models") or {}
    szd = (models.get("szd") or {}).get("entries") or []
    if not szd:
        results.append(("B2.szd_entries", False, "無 SZD 模型 entries"))
        ok = False
    for entry in szd:
        name, p = entry.get("name"), entry.get("path")
        if not p or not os.path.exists(p):
            results.append((f"B2.szd.{name}", False, f"路徑不存在：{p!r}"))
            ok = False
        else:
            kind = "DIR" if os.path.isdir(p) else "FILE"
            results.append((f"B2.szd.{name}", True, f"EXISTS {kind} {p}"))

    # B3: MH3 輕量模型 5 路徑
    mh3 = (models.get("mh3_lightweight") or {}).get("entries") or []
    if len(mh3) != 5:
        results.append(("B3.mh3_entry_count", False, f"期望 5 筆，實得 {len(mh3)}"))
        ok = False
    for entry in mh3:
        name, p = entry.get("name"), entry.get("path")
        if not p or not os.path.exists(p):
            results.append((f"B3.mh3.{name}", False, f"路徑不存在：{p!r}"))
            ok = False
        else:
            size_mb = round(os.path.getsize(p) / (1024 * 1024), 1)
            results.append((f"B3.mh3.{name}", True, f"EXISTS FILE {p} ({size_mb}MB)"))
    return ok


def check_c_gpu_mutex(results: List[Tuple[str, bool, str]]) -> bool:
    """C) gpu_mutex.py 語法檢查＋import 契約（不執行任何鎖操作）。"""
    ok = True
    # C1: 設定段路徑與實體一致
    try:
        cfg_mod = sys.modules.get("_fp_config")
        if cfg_mod is None:
            cfg_mod = _load_module("_fp_config", _CONFIG_INIT)
        cfg = cfg_mod.load_runtime_config(_YAML_PATH)
        gm = cfg.get("gpu_mutex") or {}
        if gm.get("mutex_script") != _GPU_MUTEX_CFG:
            results.append(("C0.config_mutex_script", False,
                            f"設定 mutex_script={gm.get('mutex_script')!r} ≠ {_GPU_MUTEX_CFG!r}"))
            ok = False
        else:
            results.append(("C0.config_mutex_script", True, f"設定一致 {_GPU_MUTEX_PY}"))
        if gm.get("lock_path") != _GPU_LOCK_CFG:
            results.append(("C0.config_lock_path", False,
                            f"設定 lock_path={gm.get('lock_path')!r} ≠ {_GPU_LOCK_CFG!r}"))
            ok = False
        else:
            results.append(("C0.config_lock_path", True, f"設定一致 {_GPU_LOCK}"))
    except Exception as exc:
        results.append(("C0.config_mutex", False, f"EXCEPTION {type(exc).__name__}: {exc}"))
        ok = False

    # C2: gpu_mutex.py 存在＋compile 語法檢查（不執行）
    if not os.path.isfile(_GPU_MUTEX_PY):
        results.append(("C1.mutex_file", False, f"檔案不存在：{_GPU_MUTEX_PY}"))
        return False
    try:
        with open(_GPU_MUTEX_PY, "r", encoding="utf-8") as fh:
            src = fh.read()
        compile(src, _GPU_MUTEX_PY, "exec")
        results.append(("C1.mutex_syntax", True, "compile() OK（未執行）"))
    except SyntaxError as exc:
        results.append(("C1.mutex_syntax", False, f"SYNTAX_ERROR {exc}"))
        return False

    # C3: import 契約（acquire/release/heartbeat/status 存在；lock 路徑字面一致）
    try:
        gm_mod = _load_module("_fp_gpu_mutex", _GPU_MUTEX_PY)
        missing = [fn for fn in ("acquire", "release") if not hasattr(gm_mod, fn)]
        if missing:
            results.append(("C2.mutex_import", False, f"缺函式：{missing}"))
            ok = False
        else:
            has_lock_ref = (_GPU_LOCK in src) or ("gpu.lock" in src)
            results.append(("C2.mutex_import", True,
                            "import OK（acquire/release 存在）"
                            + ("" if has_lock_ref else "；警告：原始碼未見 gpu.lock 字樣")))
            if not has_lock_ref:
                ok = False
    except Exception as exc:
        results.append(("C2.mutex_import", False, f"EXCEPTION {type(exc).__name__}: {exc}"))
        ok = False
    return ok


def main() -> int:
    # Windows 主控台預設 cp1252 無法輸出中文——強制 UTF-8（stdlib，不依賴環境變數）。
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass
    results: List[Tuple[str, bool, str]] = []
    ok_a = check_a_workflows(results)
    ok_b = check_b_paths(results)
    ok_c = check_c_gpu_mutex(results)
    overall = ok_a and ok_b and ok_c

    print("=" * 72)
    print("FILMPRINT L5 PHASE 5 DRY-RUN（L1–L4；不啟動 ComfyUI／不碰 GPU）")
    print("=" * 72)
    for label, passed, detail in results:
        print(f"[{'PASS' if passed else 'FAIL'}] {label}: {detail}")
    print("-" * 72)
    print(f"A_workflows={ok_a}  B_paths={ok_b}  C_gpu_mutex={ok_c}")
    print(f"OVERALL={'PASS' if overall else 'FAIL'}")
    print("L5 真 GPU：GATED NOT RUN（需用戶授權＋gpu_mutex；本腳本未觸碰）")
    return 0 if overall else 1


if __name__ == "__main__":
    sys.exit(main())