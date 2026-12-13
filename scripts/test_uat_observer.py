import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from uat_observer import ImageObserver


@pytest.fixture
def profile(tmp_path):
    paths = {}
    for key in ("unet", "text_encoder", "image_vae"):
        path = tmp_path / (key + ".bin")
        path.write_bytes(key.encode() * 4096)
        paths[key] = str(path)
    return {"component_paths": paths}


def test_real_process(profile):
    script = """
import sys, mmap
files = [open(p, 'rb') for p in sys.argv[1:]]
mapped = mmap.mmap(files[0].fileno(), 0, access=mmap.ACCESS_READ)
print('ready', flush=True)
sys.stdin.readline()
"""
    # Windows venv launchers proxy stdin/stdout to another PID. Start the
    # interpreter directly so the process under observation owns the files.
    exe = sys._base_executable if os.name == "nt" else sys.executable
    args = [exe, "-c", script, *profile["component_paths"].values()]
    with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
        try:
            assert child.stdout.readline().strip() == b"ready"
            evidence = {}
            observer = ImageObserver(profile, child.pid, evidence)
            observer.start()
            observer.worker.join(5)
            observer.close()
            observer.verify()
            assert evidence["pid"] == child.pid
            assert evidence["observed"]["unet"] == "mapped"
            assert evidence["observed"]["text_encoder"] == "open"
        finally:
            child.stdin.close()


def test_partial_and_replaced_file(profile):
    observer = ImageObserver(profile, os.getpid(), {})
    paths = list(observer.paths.values())
    with paths[0].open("rb"):
        observer.sample()
        with pytest.raises(RuntimeError, match="image_open_unverified"):
            observer.verify()
    paths[0].write_bytes(b"new")
    with paths[0].open("rb"), pytest.raises(RuntimeError, match="observed_file_changed"):
        observer.sample()


def test_pid_exit(profile):
    observer = ImageObserver(profile, os.getpid(), {})
    observer.proc = SimpleNamespace(is_running=lambda: False)
    with pytest.raises(RuntimeError, match="process_changed"):
        observer.sample()
