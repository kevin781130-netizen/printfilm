"""Run scripts/e2e_one_shot.py as ONE gpu job: gpu_mutex lock (D:\\AI\\cache\\gpu.lock) + Job Object tree kill, 20 min cap."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, r"D:\AI\orca-dispatch")
import gpu_job_runner  # noqa: E402

HERE = Path(__file__).resolve().parent
OUT = Path(r"D:\AI\tmp\e2e")
OUT.mkdir(parents=True, exist_ok=True)
cmd = [sys.executable, "-B", str(HERE / "e2e_one_shot.py"), *sys.argv[1:]]
runner = gpu_job_runner.GpuJobRunner(cmd, owner="claude-opus", task_id="W3628-e2e-one-shot", ttl_sec=1500,
                                     lock_path=r"D:\AI\cache\gpu.lock", audit_path=str(OUT / "gpu_audit.jsonl"),
                                     timeout=1200, frozen=False, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
res = runner.run()
print(json.dumps(res, ensure_ascii=False, default=str))
(OUT / "gpu_runner_result.json").write_text(json.dumps(res, ensure_ascii=False, default=str, indent=1) + "\n", encoding="utf-8")
