"""Local-only client for the locked CUDA workflows. Resume submitted ComfyUI jobs."""

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from .storage import checkpoint, now, png, valid, write


HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))
BASE = "http://127.0.0.1:8188"
CACHE_ARGS = ["--cache-lru", "280"]


def api(route, body=None, timeout=20):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + route, data=data, headers={"Content-Type": "application/json"})
    try:
        with HTTP.open(req, timeout=timeout) as response:
            data = response.read()
            return json.loads(data) if data else {}
    except urllib.error.HTTPError as error:
        raise RuntimeError(f"{route}: {error.code} {error.read().decode(errors='replace')}") from error


def server(comfy, logdir):
    try:
        stats = api("/system_stats", timeout=3)
    except urllib.error.URLError:
        argv = [sys.executable, str(comfy / "main.py"), "--listen", "127.0.0.1",
                "--port", "8188", "--offline", "--disable-all-custom-nodes",
                "--disable-product-tips", "--preview-method", "none",
                "--use-pytorch-cross-attention", *CACHE_ARGS]
        env = dict(os.environ, OMP_NUM_THREADS="8", MKL_NUM_THREADS="8", HF_HUB_OFFLINE="1",
                   TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1",
                   PYTHONUNBUFFERED="1", PYTHONUTF8="1")
        with (logdir / "comfyui.log").open("ab") as log:
            process = subprocess.Popen(argv, cwd=comfy, env=env, stdout=log, stderr=log,
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        for _ in range(180):
            if process.poll() is not None:
                raise RuntimeError(f"ComfyUI exited {process.returncode}; see {logdir}/comfyui.log")
            try:
                stats = api("/system_stats", timeout=2)
                break
            except urllib.error.URLError:
                time.sleep(1)
        else:
            raise TimeoutError("ComfyUI startup timeout")
    info = stats["system"]
    if stats["devices"][0]["type"] != "cuda":
        raise RuntimeError("ComfyUI must use CUDA")
    if Path(info["argv"][0]).resolve() != (comfy / "main.py").resolve():
        raise RuntimeError("The service on port 8188 uses another ComfyUI checkout")
    return {"comfyui": info["comfyui_version"], "torch": info["pytorch_version"],
            "python": info["python_version"], "gpu": stats["devices"][0]["name"],
            "argv": info["argv"][1:]}


def output_path(comfy, record):
    root = (comfy / "output").resolve()
    desc = record["output"]
    prefix = record["prefix"]
    folder = (root / prefix).parent.resolve()
    path = (root / desc["subfolder"] / desc["filename"]).resolve()
    if (not path.is_relative_to(root / "psqa") or path.parent != folder
            or not path.name.startswith(Path(prefix).name + "_") or desc["type"] != "output"):
        raise ValueError(f"Unexpected ComfyUI output descriptor: {desc}")
    return path


def in_queue(job_id):
    queue = api("/queue")
    return any(item[1] == job_id for name in ("queue_pending", "queue_running") for item in queue[name])


def execute(comfy, graph, key, path, node, mode):
    prefix = graph[node]["inputs"]["filename_prefix"]
    previous = checkpoint(path)
    recover = previous.get("fingerprint") == key and previous.get("graph") == graph
    if recover and previous.get("status") == "success":
        result = output_path(comfy, previous)
        if valid(result, previous["output_sha256"]):
            return result, previous
    if recover and previous.get("status") == "submitted":
        job_id = previous["prompt_id"]
        history = api("/history/" + job_id)
        # Recheck history after queue, since a running job can finish between calls.
        queued = job_id in history or in_queue(job_id) or job_id in api("/history/" + job_id)
    else:
        queued = False
    if not queued:
        job_id = str(uuid.uuid4())
        previous = {"status": "submitted", "fingerprint": key, "graph": graph,
                    "prefix": prefix, "prompt_id": job_id, "submitted_at": now()}
        write(path, previous)
        result = api("/prompt", {"prompt": graph, "prompt_id": job_id})
        if result.get("node_errors") or result.get("prompt_id") != job_id:
            raise RuntimeError(f"ComfyUI submission rejected: {result}")
    started = time.monotonic()
    while time.monotonic() - started < 1200:
        history = api("/history/" + job_id).get(job_id)
        if history is None:
            time.sleep(0.12)
            continue
        status = history["status"]
        previous["events"] = status["messages"]
        if status.get("status_str") != "success":
            previous.update(status="failed", finished_at=now())
            write(path, previous)
            raise RuntimeError(f"Job {job_id} failed: {status}")
        previous["output"] = history["outputs"][node]["images"][0]
        result = output_path(comfy, previous)
        previous.update(output_sha256=png(result, (768, 768), mode), status="success", finished_at=now())
        write(path, previous)
        return result, previous
    api("/interrupt", {"prompt_id": job_id})
    raise TimeoutError(f"Job {job_id} timed out. Requested a targeted interrupt; checkpoint will be retried.")
