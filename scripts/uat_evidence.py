"""Local H3 evidence. Never follow media links to third parties."""
import ctypes
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, build_opener

from knife06_preflight import NoRedirect


def command(pid):
    if type(pid) is not int or pid <= 0:
        raise ValueError("pid")
    raw = subprocess.check_output([
        "powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
        f"(Get-CimInstance Win32_Process -Filter 'ProcessId={pid}').CommandLine"
    ], timeout=20).decode("utf-8-sig").strip()
    if not raw:
        raise ValueError("command")
    count = ctypes.c_int()
    parse = ctypes.windll.shell32.CommandLineToArgvW
    parse.restype = ctypes.POINTER(ctypes.c_wchar_p)
    ptr = parse(ctypes.c_wchar_p(raw), ctypes.byref(count))
    if not ptr:
        raise ValueError("argv")
    try:
        return ptr[:count.value]
    finally:
        ctypes.windll.kernel32.LocalFree(ptr)


def weights(profile, packs, pid):
    video = profile["capability"] == "video"
    flags = {"diffusion_model": "--diffusion-model", "llm": "--llm",
             "video_vae": "--vae", "audio_vae": "--audio-vae"}
    args = command(pid) if video else []
    hashes = {}
    for key in flags if video else ("unet", "text_encoder", "image_vae"):
        path = Path(profile["component_paths"][key])
        if not path.is_absolute() or not path.is_file():
            raise RuntimeError("missing_weight")
        if video:
            flag = flags[key]
            if (args.count(flag) != 1 or any(a.startswith(flag + "=") for a in args)
                    or not path.samefile(args[args.index(flag) + 1])):
                raise RuntimeError("process_weight_mismatch")
        digest = hashlib.sha256()
        before = path.stat()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(4 * 1024 * 1024), b""):
                digest.update(block)
        after = path.stat()
        if (before.st_ino, before.st_size, before.st_mtime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns):
            raise RuntimeError("weight_changed")
        hashes[key] = digest.hexdigest()
    matches = [p["id"] for p in packs if set(hashes.values()) <= set(p["sha256"].values())]
    if len(matches) != 1:
        raise RuntimeError("pack_mismatch")
    return dict(pack=matches[0], sha256=hashes, process_args_checked=video)


def decode(path, kind):
    common = ["-v", "error", "-protocol_whitelist", "file", "-format_whitelist",
              "mov,mp4,m4a,3gp,3g2,mj2,png_pipe,jpeg_pipe,webp_pipe,image2"]
    if kind == "video":
        # Studio normalizes sd-server VP8 + PCM to WebM. FFmpeg uses a
        # shared demuxer for Matroska and WebM, so check the WebM DocType.
        with Path(path).open("rb") as handle:
            header = handle.read(64)
        if header.startswith(b"\x1aE\xdf\xa3") and b"\x42\x82\x84webm" in header:
            common[-1] += ",matroska,webm"
    data = subprocess.check_output(["ffprobe", *common, "-select_streams", "v:0",
        "-show_entries", "stream=width,height,duration:format=duration", "-of", "json", str(path)],
        timeout=30, stderr=subprocess.DEVNULL)
    probe = json.loads(data)
    stream, = probe["streams"]
    duration = float(stream.get("duration", probe.get("format", {}).get("duration", 0)))
    if min(stream["width"], stream["height"]) <= 0 or (kind == "video" and not 1 <= duration <= 5):
        raise RuntimeError("invalid_media")
    progress = subprocess.check_output(["ffmpeg", "-nostdin", "-xerror", *common, "-i", str(path),
        "-map", "0:v:0", "-vsync", "0", "-progress", "pipe:1", "-f", "null", "-"],
        timeout=120, stderr=subprocess.DEVNULL, text=True)
    frames = [int(x[6:]) for x in progress.splitlines() if x.startswith("frame=")]
    if not frames or (frames[-1] < 2 if kind == "video" else frames[-1] != 1):
        raise RuntimeError("invalid_frames")
    return dict(width=stream["width"], height=stream["height"], frames=frames[-1])


def media(url, kind):
    parsed = urlsplit(url)
    if (not parsed.path.startswith("/static/") or "\\" in url
            or (parsed.scheme, parsed.netloc) not in {
                ("", ""), ("http", "127.0.0.1:8000"), ("http", "localhost:8000")}):
        raise RuntimeError("nonlocal_output")
    client = build_opener(ProxyHandler({}), NoRedirect())
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / ("out.mp4" if kind == "video" else "out.png")
        with client.open("http://127.0.0.1:8000" + parsed.path, timeout=30) as response, path.open("wb") as out:
            while block := response.read(1024 * 1024):
                if out.tell() + len(block) > 512 * 1024**2:
                    raise RuntimeError("oversize")
                out.write(block)
        return decode(path, kind)
