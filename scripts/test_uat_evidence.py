import hashlib
import subprocess

import pytest

import uat_evidence as ev


def test_decode(tmp_path):
    for kind, ext in [("video", "mp4"), ("image", "png")]:
        path = tmp_path / ("out." + ext)
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=64x64:r=4",
                        "-frames:v", "8" if kind == "video" else "1", "-threads", "1", str(path)], check=True)
        assert ev.decode(path, kind)["frames"] == (8 if kind == "video" else 1)
        path.write_bytes(b"broken")
        with pytest.raises((subprocess.CalledProcessError, ValueError, RuntimeError)):
            ev.decode(path, kind)


def test_webm_from_local_delivery(tmp_path):
    path = tmp_path / "out.mp4"  # media() stages all videos with this name
    for container in ("webm", "matroska"):
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=s=64x64:r=4",
                        "-frames:v", "8", "-c:v", "libvpx", "-f", container, str(path)], check=True)
        if container == "webm":
            assert ev.decode(path, "video")["frames"] == 8
        else:
            with pytest.raises(subprocess.CalledProcessError):
                ev.decode(path, "video")


def test_no_remote():
    with pytest.raises(RuntimeError):
        ev.media("https://example.org/static/out.mp4", "video")


def test_weight_mismatch(tmp_path, monkeypatch):
    args, paths, hashes = [], {}, {}
    for key, flag in zip(("diffusion_model", "llm", "video_vae", "audio_vae"),
                         ("--diffusion-model", "--llm", "--vae", "--audio-vae")):
        path = tmp_path / key
        path.write_bytes(key.encode())
        paths[key] = str(path)
        hashes[key] = hashlib.sha256(key.encode()).hexdigest()
        args.extend([flag, str(path)])
    monkeypatch.setattr(ev, "command", lambda pid: args)
    profile = dict(capability="video", component_paths=paths)
    packs = [dict(id="pack", sha256=hashes)]
    assert ev.weights(profile, packs, 1)["pack"] == "pack"
    args[1] = args[3]
    with pytest.raises(RuntimeError, match="process_weight"):
        ev.weights(profile, packs, 1)
    args[1] = paths["diffusion_model"]
    path.write_bytes(b"changed")
    with pytest.raises(RuntimeError, match="pack_mismatch"):
        ev.weights(profile, packs, 1)
