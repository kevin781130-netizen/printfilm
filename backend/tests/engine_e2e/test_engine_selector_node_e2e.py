"""真實 Python → Node CLI 端對端契約測試（W3939 的 NOT VERIFIED 缺口）。

- 真的啟動 `node --experimental-strip-types engine_selector_cli.ts`，經環境變數 FILMPRINT_ENGINE_SELECTOR_CMD 由
  `run_selector` 呼叫；驗 stdout 單行 JSON、output_contract 恰 8 鍵、8 碼白名單、不洩漏路徑／stderr。
- 需要 STEPForge 引擎庫：環境變數 FILMPRINT_ENGINE_ROOT 指向含 engines/engine_selector_cli.ts 的目錄，且有 node；
  缺任一者整檔 skip（不寫死個人路徑）；也可用 `pytest tests/engine_e2e --engine-root <dir>` 指定。成功路徑的 adapter 是假的（不渲染、不用 GPU），其餘 CLI／selector 皆真。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from app.services import engine_selector_client as esc

ROOT = os.environ.get(esc.ROOT_ENV, "")
CLI = Path(ROOT) / "engines" / "engine_selector_cli.ts" if ROOT else None
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(not (CLI and CLI.is_file() and NODE),
                                reason="FILMPRINT_ENGINE_ROOT 未指向引擎庫或找不到 node")

NODE_FLAGS = ["--experimental-strip-types", "--no-warnings"]
OUT = {"rendered_path": "out/x.mp4", "codec": "h264", "width": 1280, "height": 720, "fps": 30,
       "frame_count": 90, "duration_sec": 3, "sha256": "a" * 64}
MANIFEST = {"engine": {"id": "remotion", "version": "4.0.551"}}
SECRET = "C:\\Users\\Frankie\\secret\\path TOKEN=abc123"
LEAK_PARTS = ("Frankie", "TOKEN", "abc123", "secret")

# 以真 CLI（runCli）為入口、只把 registry 換成假 adapter 的 runner（成功路徑不渲染）。
RUNNER_JS = textwrap.dedent('''
    import fs from 'node:fs';
    import { pathToFileURL } from 'node:url';
    const cliUrl = pathToFileURL(process.env.E2E_CLI_PATH).href;
    const { runCli } = await import(cliUrl);
    const argv = process.argv.slice(2);
    const input = JSON.parse(fs.readFileSync(argv[argv.indexOf('--input') + 1], 'utf8'));
    const out = %s;
    const secret = %s;
    const run = async () => {
      switch (input.scenario) {
        case 'ok': return { ...out };
        case 'throws_secret': throw new Error(secret);
        case 'reports_unavailable': { const e = new Error(secret); e.code = 'ENGINE_UNAVAILABLE'; throw e; }
        case 'short_output': { const { codec, ...rest } = out; return rest; }
        default: return { ...out };
      }
    };
    const res = await runCli(argv, { registry: { remotion: { run }, motion_canvas: { run } } });
    process.stdout.write(res.stdout);
    process.exitCode = res.exitCode;
''') % (json.dumps(OUT), json.dumps(SECRET))


def _cmd(*prefix: str) -> list[str]:
    return [NODE, *NODE_FLAGS, *prefix]


@pytest.fixture()
def runner(tmp_path, monkeypatch):
    script = tmp_path / "runner.mjs"
    script.write_text(RUNNER_JS, encoding="utf-8", newline="\n")
    monkeypatch.setenv("E2E_CLI_PATH", str(CLI))
    monkeypatch.setenv(esc.CMD_ENV, json.dumps(_cmd(str(script))))
    return script


@pytest.fixture()
def real_cli(monkeypatch):
    monkeypatch.setenv(esc.CMD_ENV, json.dumps(_cmd(str(CLI))))


def _no_leak(exc: BaseException) -> None:
    text = " ".join([str(exc), repr(exc), *(str(v) for v in vars(exc).values())])
    for part in LEAK_PARTS:
        assert part not in text, part
    assert "\\" not in text and "node" not in text.lower() and "stderr" not in text.lower()


# ---------------- 成功：stdout 單行 JSON、8 鍵 ----------------
def test_success_via_run_selector_returns_exact_eight_key_contract(runner):
    res = esc.run_selector(MANIFEST, {"scenario": "ok"}, timeout_sec=60)
    assert sorted(res) == ["engine_id", "engine_version", "output_contract"]
    assert res["engine_id"] == "remotion" and res["engine_version"] == "4.0.551"
    assert sorted(res["output_contract"]) == sorted(esc.OUTPUT_KEYS) and res["output_contract"] == OUT


def test_success_raw_stdout_is_one_json_line_with_ok_true_and_empty_stderr(runner, tmp_path):
    (tmp_path / "m.json").write_text(json.dumps(MANIFEST), encoding="utf-8")
    (tmp_path / "i.json").write_text(json.dumps({"scenario": "ok"}), encoding="utf-8")
    env = {**os.environ, "E2E_CLI_PATH": str(CLI)}
    p = subprocess.run(_cmd(str(runner), "--manifest", str(tmp_path / "m.json"), "--input", str(tmp_path / "i.json")),
                       capture_output=True, timeout=60, env=env, shell=False)
    lines = p.stdout.decode("utf-8").strip().split("\n")
    assert p.returncode == 0 and p.stderr == b"" and len(lines) == 1
    data = json.loads(lines[0])
    assert data["ok"] is True and sorted(data) == ["engine_id", "engine_version", "ok", "output_contract"]
    assert sorted(data["output_contract"]) == sorted(esc.OUTPUT_KEYS) and len(data["output_contract"]) == 8


# ---------------- 失敗：真 selector 的穩定碼 ----------------
def test_unregistered_engine_id_is_engine_not_registered_without_fallback(real_cli):
    with pytest.raises(esc.EngineSelectorError) as ei:
        esc.run_selector({"engine": {"id": "blender", "version": "1.0.0"}}, {}, timeout_sec=60)
    assert ei.value.code == "ENGINE_NOT_REGISTERED" and ei.value.fallback is None
    assert ei.value.kind == "reported" and not isinstance(ei.value, esc.EngineConfigError)
    _no_leak(ei.value)


def test_invalid_manifest_is_manifest_invalid_config_error(real_cli):
    with pytest.raises(esc.EngineConfigError) as ei:
        esc.run_selector({"engine": 5}, {}, timeout_sec=60)
    assert ei.value.code == "MANIFEST_INVALID" and ei.value.fallback is None
    _no_leak(ei.value)


def test_real_remotion_adapter_rejects_empty_input_without_rendering(real_cli):
    real_manifest = json.loads((Path(ROOT) / "engines" / "remotion" / "manifest.json").read_text(encoding="utf-8"))
    with pytest.raises(esc.EngineConfigError) as ei:
        esc.run_selector(real_manifest, {}, timeout_sec=120)
    assert ei.value.code == "INPUT_INVALID"
    _no_leak(ei.value)


def test_adapter_that_reports_unavailable_gives_fallback_hint_and_no_leak(runner):
    with pytest.raises(esc.EngineSelectorError) as ei:
        esc.run_selector(MANIFEST, {"scenario": "reports_unavailable"}, timeout_sec=60)
    assert ei.value.code == "ENGINE_UNAVAILABLE" and ei.value.fallback == "motion_canvas"
    _no_leak(ei.value)


def test_adapter_throwing_a_secret_degrades_to_engine_unavailable_without_leak(runner):
    with pytest.raises(esc.EngineSelectorError) as ei:
        esc.run_selector(MANIFEST, {"scenario": "throws_secret"}, timeout_sec=60)
    assert ei.value.code == "ENGINE_UNAVAILABLE" and ei.value.fallback is None and ei.value.kind == "reported"
    _no_leak(ei.value)


def test_adapter_output_missing_a_key_is_output_incomplete(runner):
    with pytest.raises(esc.EngineSelectorError) as ei:
        esc.run_selector(MANIFEST, {"scenario": "short_output"}, timeout_sec=60)
    assert ei.value.code == "OUTPUT_INCOMPLETE"
    _no_leak(ei.value)


# ---------------- 異常分類：timeout / died / bad_output（真 node 行程） ----------------
def _script(tmp_path: Path, body: str) -> list[str]:
    p = tmp_path / "s.mjs"
    p.write_text(body, encoding="utf-8", newline="\n")
    return _cmd(str(p))


def test_timeout_is_classified_and_not_retry_safe(tmp_path):
    cmd = _script(tmp_path, "setTimeout(() => {}, 60000);\n")
    with pytest.raises(esc.EngineSelectorError) as ei:
        esc.run_selector(MANIFEST, {}, command=cmd, timeout_sec=1.5)
    assert (ei.value.code, ei.value.kind, ei.value.retry_safe) == ("ENGINE_UNAVAILABLE", "timeout", False)
    _no_leak(ei.value)


def test_process_death_with_secret_on_stderr_is_died_and_not_leaked(tmp_path):
    body = f"process.stderr.write({json.dumps(SECRET)}); process.exit(3);\n"
    with pytest.raises(esc.EngineSelectorError) as ei:
        esc.run_selector(MANIFEST, {}, command=_script(tmp_path, body), timeout_sec=60)
    assert (ei.value.code, ei.value.kind, ei.value.retry_safe) == ("ENGINE_UNAVAILABLE", "died", False)
    _no_leak(ei.value)


def test_missing_node_binary_is_died(tmp_path):
    with pytest.raises(esc.EngineSelectorError) as ei:
        esc.run_selector(MANIFEST, {}, command=[str(tmp_path / "no-such-node")], timeout_sec=10)
    assert (ei.value.code, ei.value.kind) == ("ENGINE_UNAVAILABLE", "died")
    _no_leak(ei.value)


def test_non_json_stdout_with_exit_zero_is_bad_output(tmp_path):
    body = f"console.log({json.dumps('not json ' + SECRET)});\n"
    with pytest.raises(esc.EngineSelectorError) as ei:
        esc.run_selector(MANIFEST, {}, command=_script(tmp_path, body), timeout_sec=60)
    assert (ei.value.code, ei.value.kind, ei.value.retry_safe) == ("ENGINE_UNAVAILABLE", "bad_output", False)
    _no_leak(ei.value)


def test_non_zero_exit_after_ok_true_json_is_died(tmp_path):
    body = "console.log(JSON.stringify({ok: true})); process.exitCode = 2;\n"
    with pytest.raises(esc.EngineSelectorError) as ei:
        esc.run_selector(MANIFEST, {}, command=_script(tmp_path, body), timeout_sec=60)
    assert (ei.value.code, ei.value.kind) == ("ENGINE_UNAVAILABLE", "died")
    _no_leak(ei.value)


def test_unknown_error_code_from_real_node_stdout_degrades(tmp_path):
    body = f"console.log(JSON.stringify({{ok: false, code: 'SECRET_CODE', fallback: 'remotion', message: {json.dumps(SECRET)}}})); process.exitCode = 2;\n"
    with pytest.raises(esc.EngineSelectorError) as ei:
        esc.run_selector(MANIFEST, {}, command=_script(tmp_path, body), timeout_sec=60)
    assert ei.value.code == "ENGINE_UNAVAILABLE" and ei.value.fallback == "remotion"
    _no_leak(ei.value)


def test_ok_true_json_from_node_with_seven_keys_is_output_incomplete(tmp_path):
    seven = {k: v for k, v in OUT.items() if k != "sha256"}
    body = "console.log(JSON.stringify({ok: true, engine_id: 'remotion', engine_version: '4.0.551', output_contract: %s}));\n" % json.dumps(seven)
    with pytest.raises(esc.EngineSelectorError) as ei:
        esc.run_selector(MANIFEST, {}, command=_script(tmp_path, body), timeout_sec=60)
    assert (ei.value.code, ei.value.kind) == ("OUTPUT_INCOMPLETE", "bad_output")
    _no_leak(ei.value)
