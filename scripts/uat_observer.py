"""Read-only evidence for the single controller-owned ComfyUI PID."""
import os
from pathlib import Path
from threading import Event, Thread


def process(pid):
    import psutil
    if type(pid) is not int or pid <= 0:
        raise ValueError("pid")
    return psutil.Process(pid)


def identity(path):
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


class ImageObserver:
    def __init__(self, profile, pid, evidence):
        self.proc = process(pid)
        self.paths = {k: Path(profile["component_paths"][k])
                      for k in ("unet", "text_encoder", "image_vae")}
        self.before = {k: identity(p) for k, p in self.paths.items()}
        if len(set(self.before.values())) != len(self.paths):
            raise RuntimeError("duplicate_image_weight")
        self.evidence = evidence
        self.evidence.update(pid=pid, started=self.proc.create_time(), observed={})
        self.stop = Event()
        self.worker = Thread(target=self._watch, daemon=True)

    def sample(self):
        if not self.proc.is_running():
            raise RuntimeError("process_changed")
        found = {}
        for method, entries in (("mapped", self.proc.memory_maps(grouped=False)),
                                ("open", self.proc.open_files())):
            for entry in entries:
                path = entry.path
                if not os.path.isabs(path):
                    continue
                for key, expected in self.paths.items():
                    if os.path.normcase(path) == os.path.normcase(str(expected)):
                        if identity(expected) != self.before[key]:
                            raise RuntimeError("observed_file_changed")
                        found.setdefault(key, method)
        if not self.proc.is_running():
            raise RuntimeError("process_changed")
        self.evidence["observed"].update(found)

    def _watch(self):
        try:
            while not self.stop.is_set():
                self.sample()
                if len(self.evidence["observed"]) == len(self.paths):
                    return
                self.stop.wait(0.25)
        except Exception as exc:
            self.evidence["error"] = type(exc).__name__

    def start(self):
        self.worker.start()

    def close(self):
        if self.worker.ident is None:
            return
        self.stop.set()
        self.worker.join(timeout=5)
        if self.worker.is_alive():
            self.evidence["error"] = "sampling_timeout"

    def verify(self):
        if "error" in self.evidence or set(self.evidence["observed"]) != set(self.paths):
            raise RuntimeError("image_open_unverified")
        if any(identity(p) != self.before[k] for k, p in self.paths.items()):
            raise RuntimeError("observed_file_changed")
