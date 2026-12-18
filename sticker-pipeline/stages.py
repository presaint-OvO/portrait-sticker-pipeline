"""Adapters for the pinned critic, Prompt Lab format and the local QA renderer."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile

from PIL import Image, ImageFont

ROOT = Path(__file__).resolve().parent
BASE = ROOT.parent
QA = BASE / "portrait-sticker-qa"
GATED = BASE / "portrait-sticker-gated"
LAB = BASE / "sticker-prompt-lab"
DATA = BASE / "portrait-inputs"
RUNTIME = BASE / "runtime"
PACK = ROOT / "prompts" / "installed.json"
QWEN_REV = "89644892e4d85e24eaac8bacfd4f463576704203"
QWEN_SHA = "7de1838c87a5349b016c26a1c3f7d2bc400a3d485f95ef39a7059ffd734977a0"
QWEN_DIR = QA / ".work/models/qwen3-vl-2b"
FONT = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts/msyh.ttc"
LABELS = dict(
    happy="开心",
    crying="哭泣",
    angry="生气",
    loving="喜爱",
    shy="害羞",
    surprised="惊讶",
    confused="困惑",
    tired="疲惫",
    proud="得意",
    emotionally_touched="感动",
    kissing="飞吻",
    upset="烦躁",
    thinking="思考",
    excited="兴奋",
    frightened="害怕",
)

sys.path.insert(0, str(RUNTIME))
import baseline as baseline  # Initializes QA and Gated import paths and local caches.
RUNTIME = baseline.RUNTIME
QWEN_DIR = Path(baseline.HOST.get("qwen", QWEN_DIR)).resolve()
import render
from renderer import imaging, storage
from renderer.storage import sha, read, write, fingerprint
from reviewer import judge


LAST_VERSION = 5
SWITCH_AT = 4
RETRY_POLICY = dict(last_version=LAST_VERSION, change_seed_at=SWITCH_AT,
                    provisional_anchor=True, seed_method="source-kind-parent-v1")


def render_seed(job):
    """One replacement seed per target, stable across retries and restarts."""
    if not 1 <= job["rev"] <= LAST_VERSION:
        raise ValueError("超出五版范围")
    kind = job["kind"]
    name = "neutral" if kind == "neutral" else "expression"
    initial = read(imaging.ASSETS / f"workflows/{name}.json")["11"]["inputs"]["noise_seed"]
    if job["rev"] < SWITCH_AT:
        return initial
    key = fingerprint([RETRY_POLICY["seed_method"], job["source"], kind, job.get("parent_sha"), initial])
    candidate = int(key[:12],16)
    return candidate if candidate != initial else candidate ^ 1


def verify_rules():
    lock = read(ROOT / "review-lock.json")
    folder = ROOT / "reviewer"
    if Path(judge.__file__).resolve() != folder / "judge.py":
        raise ValueError("评审器路径不符")
    for name, expected in lock["files"].items():
        if sha(folder / name) != expected:
            raise ValueError("评审快照发生变化 " + name)
    names = ["global.json", "learned.json", *("emotions/" + k + ".json" for k in LABELS)]
    data = {n: read(folder / "rules" / n) for n in names}
    glob = data["global.json"]
    checksum = glob.pop("checksum")
    digest = hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    if digest != checksum or digest != lock["rules"]:
        raise ValueError("策略版本校验失败")
    plans = {k: data[f"emotions/{k}.json"]["plan"] for k in LABELS}
    spec = "\n".join(
        [
            judge.instructions(True, glob["neutral"]),
            judge.instructions(False, []),
            judge.AUDIT,
            json.dumps(plans, ensure_ascii=False, sort_keys=True),
        ]
    )
    if hashlib.sha256(spec.encode()).hexdigest() != glob["review_digest"]:
        raise ValueError("评审指令与策略不一致")
    return data


def recipe():
    """Do not let a resumed batch silently switch workflows or policy versions."""
    verify_rules()
    if (
        Path(render.__file__).resolve() != GATED / "render.py"
        or imaging.ASSETS != QA / "pipeline/renderer/assets"
    ):
        raise ValueError("加载了错误的出图管线")
    assets = imaging.ASSETS
    for name in ("neutral", "expression"):
        graph = read(assets / f"workflows/{name}.json")
        if graph["2"]["inputs"]["unet_name"] != "flux-2-klein-9b-fp8.safetensors":
            raise ValueError("预期 FLUX.2 Klein 9B FP8")
    sources = [
        GATED / "render.py",
        ROOT / "review-lock.json",
        assets / "presentation.json",
        assets / "style_reference.png",
        assets / "models.lock.json",
        assets / "face_detection_yunet_2023mar.onnx",
        *sorted(assets.parent.glob("*.py")),
        *sorted((assets / "workflows").glob("*.json")),
    ]
    return {p.relative_to(BASE).as_posix(): sha(p) for p in sources}


def validate_pack(pack):
    a, e = pack["anchor"], pack["expressions"]
    if (
        a.get("phase") != "anchor"
        or a.get("status") != "final"
        or not a.get("version")
        or e.get("phase") != "expression"
        or e.get("anchor") != a["version"]
    ):
        raise ValueError("中性锚点未定稿或表情使用的锚点版本不一致")
    template = a["neutral_prompt"]
    if (
        a["description_slot"] != "{person}"
        or template.count("{person}") != 1
        or hashlib.sha256(template.encode()).hexdigest() != a["neutral_prompt_sha256"]
    ):
        raise ValueError("中性模板校验失败")
    skin, look, settings = a["skin_prefix"], a["appearance"], a["settings"]
    if (
        a["model"] != "Qwen/Qwen3-VL-2B-Instruct"
        or a["revision"] != QWEN_REV
        or a["join"] != "<entire match>. <appearance description>"
        or skin["flags"] != "IGNORECASE"
        or skin["missing_prefix"] != "skip_and_report"
        or not skin["request"].strip()
        or not look["request"].strip()
        or look["mode"] != "new_description"
        or settings["do_sample"] is not False
        or not 1 <= settings["max_new_tokens"] <= 1024
        or not 1 <= settings["max_side"] <= 1024
    ):
        raise ValueError("外观描述配置与当前适配器不兼容")
    re.compile(skin["prefix_pattern"], re.I)
    entries = e["expressions"]
    if set(entries) != set(LABELS):
        raise ValueError("需要完整的 15 类表情。差异 " + ", ".join(sorted(set(LABELS) ^ set(entries))))
    for k, label in LABELS.items():
        row = entries[k]
        if (
            row.get("label") != label
            or row.get("status") != "final"
            or not row.get("version")
            or not row.get("prompt", "").strip()
        ):
            raise ValueError("表情标签或定稿状态不符 " + k)
        if "action" in row and (not row["action"].strip() or row["prompt"].count(row["action"]) != 1):
            raise ValueError("可替换动作段必须在提示词中恰好出现一次 " + k)


def install_prompts():
    # Deliberately reachable only by the dedicated install command.
    pack = {
        key: read(LAB / "templates" / name)
        for key, name in (("anchor", "anchor-final.json"), ("expressions", "expressions-final.json"))
    }
    validate_pack(pack)
    write(PACK, pack)
    return fingerprint(pack)


def installed():
    if not PACK.exists():
        raise ValueError("尚未安装定稿提示词。此时不能创建生图批次。")
    pack = read(PACK)
    validate_pack(pack)
    return pack


def checked(path, expected):
    if not expected or not storage.valid(path, expected):
        raise ValueError("图片不存在或哈希不符 " + str(path))
    return path


class Captioner:
    """Single CPU producer. No unloading or preemption of shared CUDA models."""

    model = None

    def ask(self, image, text, settings):
        import torch

        if self.model is None:
            from transformers import AutoProcessor, Qwen3VLForConditionalGeneration

            torch.set_num_threads(min(8, os.cpu_count() or 1))
            checked(QWEN_DIR / "model.safetensors", QWEN_SHA)
            self.proc = AutoProcessor.from_pretrained(QWEN_DIR, local_files_only=True)
            self.model = Qwen3VLForConditionalGeneration.from_pretrained(
                QWEN_DIR, dtype=torch.float32, local_files_only=True
            ).eval()
        messages = [
            dict(role="user", content=[dict(type="image", image=image), dict(type="text", text=text)])
        ]
        data = self.proc.apply_chat_template(
            messages, tokenize=True, add_generation_prompt=True, return_dict=True, return_tensors="pt"
        )
        with torch.inference_mode():
            result = self.model.generate(
                **data, max_new_tokens=settings["max_new_tokens"], do_sample=False
            )
        return self.proc.decode(result[0, data["input_ids"].shape[1] :], skip_special_tokens=True).strip()

    def describe(self, photo, config):
        settings = config["settings"]
        photo.thumbnail((settings["max_side"],) * 2, Image.Resampling.LANCZOS)
        skin = config["skin_prefix"]
        first = self.ask(photo, skin["request"], settings)
        match = re.match(skin["prefix_pattern"], first, re.I)
        if not match or not match.group(0).strip():
            raise MissingPrefix("肤色前缀无法提取，已保留原编号，等待复核")
        second = self.ask(photo, config["appearance"]["request"], settings)
        if len(second.split()) < 6:
            raise ValueError("外观描述不完整")
        return dict(
            description=match.group(0) + ". " + second, skin_response=first, appearance_response=second
        )


class MissingPrefix(ValueError):
    pass


class Stages:
    def __init__(self, root, pack, inputs=None):
        if inputs is None:
            inputs = root / "sources" if (root / "sources").is_dir() else DATA / "inputs"
        validate_pack(pack)
        self.root, self.pack, self.inputs = root, pack, inputs
        self.rules = verify_rules()
        self.captioner = Captioner()
        self.template = pack["anchor"]["neutral_prompt"]
        self.expressions = pack["expressions"]["expressions"]
        self.version = read(ROOT / "review-lock.json")["rules"]
        self.review_files = read(ROOT / "review-lock.json")["files"]

    def home(self, j):
        return self.root / "items" / j["pid"]

    def path(self, j):
        return self.home(j) / j["kind"] / ("v" + str(j["rev"])) / (j["kind"] + ".png")

    def source(self, j):
        original = self.inputs / (j["pid"] + ".jpg")
        return checked(original if original.is_file() else self.inputs / (j["pid"] + ".png"), j["source"])

    def references(self, j):
        self.source(j)
        photo = checked(self.home(j) / "input.png", j["photo"])
        anchor = None
        if j["kind"] != "neutral":
            anchor = checked(
                self.home(j) / "neutral" / ("v" + str(j["parent_rev"])) / "neutral.png", j["parent_sha"]
            )
        return photo, anchor

    def prepare(self, j):
        path = self.home(j)
        path.mkdir(parents=True, exist_ok=True)
        photo, crop, framing = imaging.prepare_photo(self.source(j), None, None)
        photo.save(path / "input.tmp.png")
        (path / "input.tmp.png").replace(path / "input.png")
        appearance = self.captioner.describe(crop, self.pack["anchor"])
        self.source(j)
        write(path / "appearance.json", dict(**appearance, framing=framing, source_sha256=j["source"]))
        return dict(
            prompt=self.template.replace("{person}", appearance["description"]),
            photo=sha(path / "input.png"),
        )

    def draw(self, j):
        _, anchor = self.references(j)
        target = self.path(j)
        seed = render_seed(j)
        out = render.generate(
            QA, self.source(j), anchor, j["kind"], j["prompt"], target.parent, revision=j["rev"], noise_seed=seed
        )
        if out.resolve() != target.resolve():
            raise ValueError("出图目录与任务不符")
        self.references(j)
        return dict(digest=storage.png(target, (768, 768), "RGB"), seed=seed)

    def editable(self, j, prompt):
        if j["kind"] == "neutral":
            before, _, after = self.template.partition("{person}")
            if not prompt.startswith(before) or not prompt.endswith(after):
                raise ValueError("中性模板发生变化")
            return before, prompt[len(before):len(prompt)-len(after)], after
        base = self.expressions[j["kind"]]
        if base.get("action"):
            before, _, after = base["prompt"].partition(base["action"])
            if not prompt.startswith(before) or not prompt.endswith(after):
                raise ValueError("表情模板保护段发生变化")
            return before, prompt[len(before):len(prompt)-len(after)], after
        return "", prompt, ""

    def repair(self, j, verdict):
        before, body, after = self.editable(j, j["prompt"])
        first = self.editable(j, j.get("first_prompt", j["prompt"]))[1]
        result = judge.patches.apply(body, verdict["edits"], verdict,
                                     neutral=j["kind"]=="neutral", first=first)
        return before + result + after

    def review(self, j):
        # judge.instructions loads Markdown on every call. Guard against edits mid-run.
        for doc in ("anchor.md", "expression.md"):
            if sha(judge.RULES / doc) != self.review_files["rules/" + doc]:
                raise ValueError("已冻结的评审规则发生变化 " + doc)
        photo, anchor = self.references(j)
        kind = j["kind"]
        key = f"{j['pid']}/{kind}/v{j['rev']}"
        candidate = checked(self.path(j), j["digest"])
        row = dict(
            key=key,
            kind=kind,
            human="",
            prior=j["prior"],
            recheck=j["unsure"] or None,
            target=self.editable(j, j["prompt"])[1],
            first_target=self.editable(j, j.get("first_prompt",j["prompt"]))[1],
            previous_targets=[self.editable(j,p)[1] for p in j.get("previous_prompts",[])],
            terminal=j["rev"]>=LAST_VERSION,
            images=[photo, candidate],
        )
        if not anchor:
            feedback = self.rules["global.json"]["neutral"]
        else:
            feedback = []
            row.update(
                images=[photo, anchor, candidate],
                plan=self.rules[f"emotions/{kind}.json"]["plan"],
                expression=LABELS[kind],
            )
        # One isolated, ephemeral, read-only Codex execution per candidate.
        verdicts, version, spec = judge.review([row], feedback, self.root / "scratch")
        self.references(j)
        checked(candidate, j["digest"])
        result = verdicts[key]
        next_prompt = None
        if result["verdict"] == "fail" and j["rev"] < LAST_VERSION:
            next_prompt = self.repair(j, result)
            if next_prompt.strip() == j["prompt"].strip():
                raise ValueError("退回未给出新的单图修改，重新评审原图")
        return dict(review=result, version=version, spec=spec, next_prompt=next_prompt)

    def pick(self, j):
        photo, anchor = self.references(j)
        kind = j["kind"]
        refs = [photo, anchor] if anchor else [photo]
        criteria = (self.rules[f"emotions/{kind}.json"]["plan"] if anchor
                    else self.rules["global.json"]["neutral"])
        candidates = {r["rev"]: checked(self.path(r), r["digest"]) for r in j["candidates"]}
        if sorted(candidates) != list(range(1, LAST_VERSION + 1)):
            raise ValueError("择优需要同一目标的第 1 至 5 版")
        result = judge.pick_best(kind, refs, candidates, criteria, self.root / "scratch",
                                 self.root / "unpassed" / j["pid"] / kind, minimum=LAST_VERSION)
        self.references(j)
        for r in j["candidates"]:
            checked(self.path(r), r["digest"])
        return result

    def sheet(self, j):
        pid = j["pid"]
        photo, anchor = self.references(j)
        rows = {r["kind"]: r for r in j["tiles"]}
        if set(rows) != set(LABELS) or len(j["tiles"]) != 15:
            raise ValueError("尚未集齐 15 张表情")
        parent = rows["happy"]["parent_sha"]
        neutral = j["neutral"]
        if (
            neutral["digest"] != parent
            or neutral["pid"] != pid
            or neutral["stage"] not in ("approved", "fallback")
            or neutral["kind"] != "neutral"
            or anchor != self.path(neutral)
        ):
            raise ValueError("中性锚点不匹配")
        manifest = dict(
            pid=pid,
            source_sha256=j["source"],
            photo_sha256=j["photo"],
            anchor_sha256=parent,
            anchor_version=neutral["rev"],
            rules=self.version,
            prompts=fingerprint(self.pack),
            expressions={},
        )
        labels = {k: {"label": v} for k, v in LABELS.items()}
        unpassed = [k for k in LABELS if rows[k]["stage"] == "fallback"]
        input_label = "输入照片"
        if neutral["stage"] == "fallback":
            unpassed.insert(0,"neutral")
            input_label = "输入照片（锚点未通过）"
            manifest.update(anchor_status="未通过", anchor_reason=neutral["reason"])
        if unpassed:
            manifest.update(status="未通过", unpassed=unpassed)
        dest = self.root / ("unpassed" if unpassed else "completed") / pid
        if unpassed:
            dest = dest / "sheet"
        with tempfile.TemporaryDirectory(dir=self.root) as tmp:
            tiles = Path(tmp) / pid
            tiles.mkdir()
            shutil.copyfile(photo, tiles / "input.png")
            checked(tiles / "input.png", j["photo"])
            for key in LABELS:
                tile = rows[key]
                if (
                    tile["stage"] not in ("approved", "fallback")
                    or tile["pid"] != pid
                    or tile["parent_sha"] != parent
                    or tile["parent_rev"] != neutral["rev"]
                    or tile["source"] != j["source"]
                ):
                    raise ValueError("禁止混用其他人物或锚点的表情")
                path = tiles / (key + ".png")
                shutil.copyfile(self.path(tile), path)
                checked(path, tile["digest"])
                manifest["expressions"][key] = dict(version=tile["rev"], sha256=tile["digest"])
                if key in unpassed:
                    labels[key]["label"] += "（未通过）"
                    manifest["expressions"][key].update(status="未通过", reason=tile["reason"])
            output = imaging.make_sheet(tiles, labels, ImageFont.truetype(str(FONT), 27), input_label=input_label)
            manifest["sheet_sha256"] = storage.png(output, (2082, 2282), "RGB")
            self.references(j)
            ready = Path(tmp) / "ready"
            ready.mkdir()
            output.rename(ready / output.name)
            write(ready / "manifest.json", manifest)
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.exists():
                if read(dest / "manifest.json") != manifest:
                    raise ValueError("发现不同的同名成品，未覆盖")
                checked(dest / output.name, manifest["sheet_sha256"])
            else:
                ready.rename(dest)
        return dict(digest=manifest["sheet_sha256"])
