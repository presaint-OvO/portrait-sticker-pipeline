"""One immutable sticker attempt on the existing local ComfyUI queue."""
import logging
import copy
import re
import shutil
import sys
import threading
import time
import uuid
from pathlib import Path

from PIL import Image, ImageOps

_import_lock = threading.Lock()


def _renderer(qa):
    # Read the sibling checkout without writing even its Python bytecode.
    pipeline = qa / "pipeline"
    with _import_lock:
        old = sys.dont_write_bytecode
        sys.dont_write_bytecode = True
        sys.path.insert(0, str(pipeline))
        try:
            from renderer import comfy, imaging, storage
        finally:
            sys.path.pop(0)
            sys.dont_write_bytecode = old
    for module in (comfy, imaging, storage):
        if Path(module.__file__).resolve().parent != pipeline / "renderer":
            raise RuntimeError("Renderer loaded from a different checkout")
    return comfy, imaging, storage


def _stage(src, dst, storage):
    if storage.valid(dst, storage.sha(src)):
        return
    tmp = dst.with_suffix(".part")
    shutil.copyfile(src, tmp)
    tmp.replace(dst)


def _cleanup(client, storage, root, folder, attempt):
    """Remove only verified, disposable copies owned by this attempt."""
    prefix = "psqa/gated/" + attempt["namespace"]
    evidence = folder / "evidence" / attempt["kind"]
    inputs, outputs = root / "input" / prefix, root / "output" / prefix
    if not (inputs.exists() or outputs.exists()):
        return
    if inputs.resolve() != inputs or outputs.resolve() != outputs:
        raise ValueError("Unexpected symlink in ComfyUI staging path")
    owned = {inputs / "reference.png": attempt["reference_sha256"]}
    if attempt["kind"] == "neutral":
        owned[inputs / "style.png"] = storage.sha(folder / "style.png")
    for step in ("generation", "cutout"):
        job = storage.read(evidence / (step + ".json"))
        output = client.output_path(root, job)
        if output.parent != outputs:
            raise ValueError("Unexpected output directory")
        owned[output] = job["output_sha256"]
        if step == "generation":
            owned[inputs / "raw.png"] = job["output_sha256"]
    for path, digest in owned.items():
        if path == path.resolve() and storage.valid(path, digest):
            path.unlink()
    for directory in (inputs, outputs):
        if directory.exists() and not any(directory.iterdir()):
            directory.rmdir()


def _finish(client, storage, root, folder, attempt, target):
    try:
        _cleanup(client, storage, root, folder, attempt)
    except OSError:
        logging.warning("Local result is valid but staging cleanup failed", exc_info=True)
    return target


def combined_graph(graph, cut):
    """Feed decoded pixels to BiRefNet in the same GPU job, retaining both PNG outputs."""
    result = copy.deepcopy(graph)
    raw = graph["17"]["inputs"]["images"]
    names = {k: "cut_" + k for k in cut if k != "1"}
    for k, name in names.items():
        node = copy.deepcopy(cut[k])
        for key, value in node["inputs"].items():
            if isinstance(value, list) and len(value) == 2 and value[0] in cut:
                node["inputs"][key] = raw if value[0] == "1" else [names[value[0]], value[1]]
        result[name] = node
    return result


def _execute(client, storage, root, graph, node, mode, path, key):
    """Resume a single stage. A timeout must never interrupt a shared GPU."""
    prefix = graph[node]["inputs"]["filename_prefix"]
    job = storage.checkpoint(path)
    resume = job.get("fingerprint") == key and job.get("graph") == graph and job.get("prefix") == prefix
    if resume and job.get("status") == "success":
        result = client.output_path(root, job)
        cut_ok = True
        if "cut_6" in graph:
            saved = storage.checkpoint(path.with_name("cutout.json"))
            cut_ok = (saved.get("prompt_id") == job["prompt_id"] and
                      storage.valid(client.output_path(root, saved), saved.get("output_sha256")))
        if cut_ok and storage.valid(result, job["output_sha256"]):
            return result
    queued = False
    if resume and job.get("status") == "submitted":
        jid = str(uuid.UUID(job["prompt_id"]))
        queued = client.in_queue(jid) or jid in client.api("/history/" + jid)
    if not queued:
        jid = str(uuid.uuid4())
        job = dict(status="submitted", fingerprint=key, graph=graph, prefix=prefix,
                   prompt_id=jid, submitted_at=storage.now())
        storage.write(path, job)
        ack = client.api("/prompt", {"prompt": graph, "prompt_id": jid})
        if ack.get("node_errors") or ack.get("prompt_id") != jid:
            raise RuntimeError(f"ComfyUI rejected {jid}: {ack.get('node_errors')}")
    deadline = time.monotonic() + 1200
    while time.monotonic() < deadline:
        history = client.api("/history/" + jid).get(jid)
        if history is None:
            time.sleep(.4)
            continue
        job.update(events=history["status"]["messages"], finished_at=storage.now())
        if history["status"].get("status_str") != "success":
            storage.write(path, dict(job, status="failed"))
            raise RuntimeError(f"ComfyUI job {jid} failed, see {path}")
        job["output"] = history["outputs"][node]["images"][0]
        result = client.output_path(root, job)
        digest = storage.png(result, (768, 768), mode)
        if "cut_6" in graph:
            mask = dict(job, output=history["outputs"]["cut_6"]["images"][0],
                        prefix=graph["cut_6"]["inputs"]["filename_prefix"], status="success")
            mask["output_sha256"] = storage.png(client.output_path(root, mask), (768, 768), "RGBA")
            storage.write(path.with_name("cutout.json"), mask)
        storage.write(path, dict(job, status="success", output_sha256=digest))
        return result
    raise TimeoutError(f"ComfyUI job {jid} still pending, retry this attempt to resume")


def generate(qa: Path, source: Path, anchor: Path | None, kind: str, prompt: str, folder: Path, *, revision=1, noise_seed=None) -> Path:
    """Call with an approved anchor for expressions and a fresh directory for each revision."""
    qa, source, folder = qa.resolve(), source.resolve(), folder.resolve()
    if folder.is_relative_to(qa) or not prompt.strip():
        raise ValueError("Use a separate output directory and a non-empty prompt")
    client, imaging, storage = _renderer(qa)
    assets = imaging.ASSETS
    neutral = kind == "neutral"
    if neutral != (anchor is None) or (not neutral and kind not in storage.read(assets / "emotions.json")):
        raise ValueError("Expected neutral without an anchor, or a known expression with an anchor")
    if not re.fullmatch("[a-z_]+", kind):
        raise ValueError("Invalid sticker type")
    root = (Path(storage.read(qa / ".work/host.json")["runtime"]) / ".runtime/ComfyUI").resolve()
    if folder.is_relative_to(root) or source.is_relative_to(folder) or (
            anchor and anchor.resolve().is_relative_to(folder)):
        raise ValueError("Attempt must be separate from inputs and the ComfyUI checkout")
    workflow = "neutral" if neutral else "expression"
    graph = storage.read(assets / f"workflows/{workflow}.json")
    cut = storage.read(assets / "workflows/cutout.json")
    settings = storage.read(assets / "presentation.json")
    recipe = dict(kind=kind, prompt=prompt, source_sha256=storage.sha(source),
                  anchor_sha256=None if neutral else storage.png(anchor, (768, 768), "RGB"),
                  style_sha256=storage.sha(assets / "style_reference.png") if neutral else None,
                  workflow_sha256=storage.fingerprint([graph, cut, settings]),
                  imaging_sha256=storage.sha(Path(imaging.__file__)),
                  models_sha256=storage.sha(assets / "models.lock.json"))
    target = folder / f"{kind}.png"
    record = folder / "attempt.json"
    evidence = folder / "evidence" / kind
    with storage.lock(folder / "render.lock"):
        saved = storage.read(record) if record.exists() else None
        # Jobs in flight during an upgrade resume with their original graph and seed.
        fused = saved is None or saved.get("mode") == "combined"
        if fused:
            # A caller may pin an explicit seed. A resumed job must match its receipt.
            if noise_seed is not None:
                if type(noise_seed) is not int or not 0 <= noise_seed < 2**53:
                    raise ValueError("Invalid workflow seed")
                graph["11"]["inputs"]["noise_seed"] = noise_seed
            elif saved is not None and "seed" in saved:
                graph["11"]["inputs"]["noise_seed"] = saved["seed"]
            recipe.update(mode="combined", revision=revision, seed=graph["11"]["inputs"]["noise_seed"])
        key = storage.fingerprint(recipe)
        if record.exists():
            attempt = storage.read(record)
            if (attempt["fingerprint"] != key or any(attempt.get(k) != v for k, v in recipe.items())
                    or not re.fullmatch("[0-9a-f]{20}", attempt["namespace"])):
                raise ValueError("A modified prompt or reference needs a new attempt directory")
            if storage.valid(target, attempt.get("output_sha256")) and all(
                    storage.valid(evidence / f"{stage}.json", attempt.get(f"{stage}_evidence_sha256"))
                    for stage in ("generation", "cutout")):
                return _finish(client, storage, root, folder, attempt, target)
        else:
            attempt = dict(**recipe, fingerprint=key, namespace=uuid.uuid4().hex[:20])
            storage.write(record, attempt)
        stats = client.api("/system_stats", timeout=5)
        if (Path(stats["system"]["argv"][0]).resolve() != root / "main.py"
                or stats["devices"][0]["type"] != "cuda"):
            raise RuntimeError("Expected the configured CUDA ComfyUI on port 8188")
        prefix = "psqa/gated/" + attempt["namespace"]
        for area in ("input", "output"):
            if (root / area / prefix).resolve() != root / area / prefix:
                raise ValueError("Unexpected symlink in ComfyUI staging path")
        inputs = root / "input" / prefix
        inputs.mkdir(parents=True, exist_ok=True)
        if neutral:
            _, ref, framing = imaging.prepare_photo(source, None, None)
            if not storage.valid(source, recipe["source_sha256"]):
                raise ValueError("Source changed during staging")
            attempt["framing"] = framing
            ref.save(folder / "anchor_input.png")
            with Image.open(assets / "style_reference.png") as guide:
                style = ImageOps.pad(guide.convert("RGB"), (768, 768), method=Image.Resampling.LANCZOS,
                                     color="white")
                style.save(folder / "style.png")
            _stage(folder / "style.png", inputs / "style.png", storage)
            graph["21"]["inputs"]["image"] = prefix + "/style.png"
        reference = folder / "anchor_input.png" if neutral else anchor
        _stage(reference, inputs / "reference.png", storage)
        attempt["reference_sha256"] = storage.sha(inputs / "reference.png")
        if not neutral and attempt["reference_sha256"] != recipe["anchor_sha256"]:
            raise ValueError("Anchor changed during staging")
        graph["1"]["inputs"]["image"] = prefix + "/reference.png"
        graph["5"]["inputs"]["text"] = prompt
        graph["17"]["inputs"]["filename_prefix"] = prefix + "/generated"
        cut["6"]["inputs"]["filename_prefix"] = prefix + "/cutout"
        if fused:
            graph = combined_graph(graph, cut)
        raw = _execute(client, storage, root, graph, "17", "RGB", evidence / "generation.json",
                       storage.fingerprint([key, attempt["reference_sha256"]]))
        if fused:
            mask = client.output_path(root, storage.read(evidence / "cutout.json"))
        else:
            _stage(raw, inputs / "raw.png", storage)
            cut["1"]["inputs"]["image"] = prefix + "/raw.png"
            mask = _execute(client, storage, root, cut, "6", "RGBA", evidence / "cutout.json",
                            storage.fingerprint([key, storage.sha(raw)]))
        tmp = target.with_suffix(".part.png")
        imaging.present(raw, mask, tmp, settings, keep_symbols=not neutral)
        attempt.update(output_sha256=storage.png(tmp, (768, 768), "RGB"),
                       generation_evidence_sha256=storage.sha(evidence / "generation.json"),
                       cutout_evidence_sha256=storage.sha(evidence / "cutout.json"),
                       finished_at=storage.now())
        tmp.replace(target)
        storage.write(record, attempt)
        return _finish(client, storage, root, folder, attempt, target)
