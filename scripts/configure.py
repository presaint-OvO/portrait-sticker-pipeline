"""Check or obtain the exact generation assets. Does not start any generation job."""
import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[1]
qa = root/"portrait-sticker-qa"
def read(path):
    return json.loads(path.read_text("utf-8-sig"))
def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream,"sha256").hexdigest()

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--runtime",type=Path,default=root/"runtime")
    p.add_argument("--qwen",type=Path,default=qa/".work/models/qwen3-vl-2b")
    p.add_argument("--download",action="store_true",help="Clone pinned ComfyUI and download missing model files")
    a=p.parse_args()
    runtime=a.runtime.resolve()
    qwen=a.qwen.resolve()
    comfy=runtime/".runtime/ComfyUI"
    spec=read(root/"upstream.lock.json")["ComfyUI"]
    if not (comfy/"main.py").is_file() and a.download:
        comfy.parent.mkdir(exist_ok=True,parents=True)
        if not (comfy/".git").is_dir():
            subprocess.run(["git","init",str(comfy)],check=True)
        subprocess.run(["git","-C",str(comfy),"fetch","--depth=1",spec["repo"],spec["commit"]],check=True)
        subprocess.run(["git","-C",str(comfy),"checkout","--detach",spec["commit"]],check=True)
    rev=subprocess.check_output(["git","-C",str(comfy),"rev-parse","HEAD"],text=True).strip()
    if rev!=spec["commit"] or not (comfy/"main.py").is_file():
        raise SystemExit("Unexpected ComfyUI version. Use a separate runtime at "+spec["commit"])
    models=comfy/"models"
    q=read(root/"qwen.lock.json")
    if a.download:
        from huggingface_hub import hf_hub_download
        subprocess.run([sys.executable,str(qa/"pipeline/fetch_models.py"),str(models)],check=True)
        qwen.mkdir(parents=True,exist_ok=True)
        for name,h in q["files"].items():
            dest=qwen/name
            if dest.exists():
                continue
            cached=Path(hf_hub_download(q["repo"],name,revision=q["revision"]))
            if sha(cached)!=h:
                raise SystemExit("Unexpected Qwen file "+name)
            tmp=dest.with_suffix(".part")
            shutil.copyfile(cached,tmp)
            tmp.replace(dest)
    assets=qa/"pipeline/renderer/assets"
    for m in read(assets/"models.lock.json"):
        if sha(models/m["destination"])!=m["sha256"]:
            raise SystemExit("Unexpected model contents "+m["destination"])
    for name,h in q["files"].items():
        if sha(qwen/name)!=h:
            raise SystemExit("Unexpected Qwen contents "+name)
    host=qa/".work/host.json"
    host.parent.mkdir(parents=True,exist_ok=True)
    config=dict(runtime=str(runtime),qwen=str(qwen))
    tmp=host.with_suffix(".tmp")
    tmp.write_text(json.dumps(config,ensure_ascii=False,indent=2)+"\n","utf8")
    tmp.replace(host)
    print("Pinned ComfyUI, four inference assets and Qwen3-VL verified. Local paths saved in .work/host.json.")
if __name__=="__main__":
    main()
