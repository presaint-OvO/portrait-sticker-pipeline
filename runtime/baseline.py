"""Local launcher for the two upstream checkouts. No publishing or batch supervisor."""
import json
import os
from pathlib import Path
import sys

RUNTIME = Path(__file__).resolve().parent
ROOT = RUNTIME.parent
GATED = ROOT / "portrait-sticker-gated"
QA = ROOT / "portrait-sticker-qa"
WORK = QA / ".work"
ASSETS = QA / "pipeline" / "renderer" / "assets"
HOST = json.loads((WORK / "host.json").read_text("utf-8-sig")) if (WORK / "host.json").is_file() else {}
RUNTIME = Path(HOST.get("runtime", RUNTIME)).resolve()
COMFY = RUNTIME / ".runtime" / "ComfyUI"
os.environ.setdefault("MPLCONFIGDIR", str(RUNTIME / ".cache/matplotlib"))
os.environ.setdefault("MODELSCOPE_CACHE", str(RUNTIME / ".cache/modelscope"))
os.environ.setdefault("HF_HOME", str(RUNTIME / ".cache/huggingface"))
sys.path.insert(0, str(QA / "pipeline"))
sys.path.insert(0, str(GATED))


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def gpu_server():
    from renderer import comfy
    logs = WORK / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    print("Starting CUDA ComfyUI on 127.0.0.1:8188", flush=True)
    stats = comfy.server(COMFY, logs)
    print("ComfyUI", stats["comfyui"], stats["gpu"], flush=True)
    names = set()
    for workflow in ("neutral", "expression", "cutout"):
        nodes = read(ASSETS / f"workflows/{workflow}.json")
        names.update(item["class_type"] for item in nodes.values())
    for name in sorted(names):
        if name not in comfy.api("/object_info/" + name):
            raise RuntimeError("Missing workflow node " + name)
    print(len(names), "workflow node types OK")
    return stats
