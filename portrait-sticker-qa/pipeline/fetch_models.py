"""Materialize the four frozen weights into a ComfyUI model directory."""
import argparse
import hashlib
import json
import shutil
from pathlib import Path

from huggingface_hub import hf_hub_download


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("models", type=Path)
    args = parser.parse_args()
    base = Path(__file__).parent / "renderer/assets"
    for model in json.loads((base / "models.lock.json").read_text("utf-8-sig")):
        dest = args.models / model["destination"]
        if dest.exists():
            if sha(dest) == model["sha256"]:
                continue
            raise RuntimeError(f"Existing model checksum mismatch: {dest}")
        cached = Path(hf_hub_download(model["repo"], model["path"], revision=model["revision"]))
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(".part")
        shutil.copyfile(cached, tmp)
        if tmp.stat().st_size != model["size"] or sha(tmp) != model["sha256"]:
            raise RuntimeError(f"Downloaded model checksum mismatch: {dest.name}")
        tmp.replace(dest)
        print(dest.name, flush=True)
