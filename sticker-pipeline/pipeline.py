"""Control the isolated sticker pipeline. No worker is started implicitly."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from PIL import Image

import stages
import engine
from stages import read, sha, storage

RUNS = stages.ROOT / "runs"


def check_environment(full=False):
    stages.recipe()
    lock = read(stages.ROOT / "review-lock.json")
    rules = stages.verify_rules()
    print(f"Gated {lock['commit'][:7]}  规则 {lock['rules'][:12]}")
    print(
        f"锚点 + {len(stages.LABELS)} 类表情，{len(rules['global.json']['policies'])} 条策略，"
        f"{len(rules['learned.json'])} 条观察记录"
    )
    if Path(read(stages.QA / ".work/host.json")["runtime"]).resolve() != stages.RUNTIME:
        raise ValueError("QA 运行环境路径不符")
    if not stages.FONT.is_file():
        raise FileNotFoundError(stages.FONT)
    if not (stages.baseline.COMFY / "main.py").is_file():
        raise ValueError("缺少 ComfyUI")
    for item in read(stages.imaging.ASSETS / "models.lock.json"):
        path = stages.baseline.COMFY / "models" / item["destination"]
        if path.stat().st_size != item["size"] or (full and sha(path) != item["sha256"]):
            raise ValueError("权重校验失败 " + path.name)
    qwen = stages.QWEN_DIR / "model.safetensors"
    if not qwen.is_file() or (full and sha(qwen) != stages.QWEN_SHA):
        raise ValueError("人像描述权重校验失败")
    if not shutil.which("codex"):
        raise FileNotFoundError("找不到 Codex CLI，请检查桌面版安装及 PATH")
    print("QA / FLUX.2 Klein 9B FP8 / BiRefNet / Qwen3-VL / Codex CLI 已定位")


def selection(ids=None, verify=False):
    rows = read(stages.DATA / "selected.json")
    ordered = {r["id"]: r["sha256"] for r in rows}
    if not ordered or len(ordered) != len(rows) or len(set(ordered.values())) != len(rows):
        raise ValueError("输入清单为空或有重复记录")
    if ids is not None:
        if not ids or len(set(ids)) != len(ids) or set(ids) - set(ordered):
            raise ValueError("输入编号重复或不在入选清单内")
        ordered = {pid: ordered[pid] for pid in ids}
    for pid, digest in ordered.items():
        if not re.fullmatch(r"p[0-9]{4}", pid):
            raise ValueError("输入编号无效")
        path = stages.DATA / "inputs" / (pid + ".png")
        if not path.is_file() or (verify and sha(path) != digest):
            raise ValueError("输入不存在或哈希不匹配 " + pid)
    return ordered


def external_photos(files):
    if len(files) > 9999:
        raise ValueError("批次编号只支持 1 至 9999 张照片")
    records, paths, seen = {}, {}, set()
    for i, name in enumerate(files, 1):
        path = Path(name).resolve(strict=True)
        digest = sha(path)
        if digest in seen:
            raise ValueError(f"批次内有重复输入 {path.name}")
        seen.add(digest)
        with Image.open(path) as im:
            if im.format not in {"PNG", "JPEG"} or getattr(im, "n_frames", 1) != 1:
                raise ValueError("请输入单张 JPEG 或 PNG 照片")
            pid = f"p{i:04d}"
            stored = pid + (".jpg" if im.format == "JPEG" else ".png")
            records[pid] = dict(filename=path.name, sha256=digest, size=im.size)
            im.load()
        paths[stored] = path
    return records, paths


def run_folder(name, create=False):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,35}", name) or Path(name).is_reserved():
        raise ValueError("批次名请使用 1–36 位英文字母、数字、下划线、短横线，并以字母或数字开头")
    root = RUNS / name
    if root.resolve().parent != RUNS.resolve():
        raise ValueError("批次路径无效")
    if create:
        if root.exists():
            raise ValueError("该批次已存在，请用 run 续跑或换一个批次名")
    elif not (root / "queue.sqlite3").is_file():
        raise ValueError("找不到批次 " + name)
    return root


def describe(q):
    result = q.status()
    counts = result["counts"]
    print(
        f"{q.root.name}   拼图 {counts.get('done', 0)}/{result['total']}   "
        f"通过 {counts.get('approved', 0)} 张   驳回 {counts.get('rejected', 0)} 版   "
        f"择优未通过 {counts.get('fallback', 0)} 张   "
        f"挂起 {counts.get('held', 0)} 项   " + ("已请求暂停" if result["paused"] else "")
    )
    print(
        "待处理及进行中  "
        + "  ".join(f"{k} {counts.get(k, 0)}" for k in ("prepare", "draw", "review", "pick", "sheet"))
    )
    for item in result["details"]:
        print(
            "挂起" if item["held"] else "已领取",
            item["pid"],
            item["kind"],
            "v" + str(item["rev"]),
            item["stage"],
            item["reason"],
        )


def inspect_job(q, pid, kind):
    jobs = q.db.execute("SELECT * FROM jobs WHERE pid=? AND kind=? ORDER BY rev", (pid, kind)).fetchall()
    if not jobs:
        raise ValueError("未创建该目标")
    for row in jobs:
        job = dict(row)
        job["events"] = [
            dict(e, data=json.loads(e["data"]))
            for e in q.db.execute(
                "SELECT at,stage,action,data FROM events WHERE job=? ORDER BY seq", (row["id"],)
            )
        ]
        print(json.dumps(job, indent=2, ensure_ascii=False))


def execute(root, workers):
    if workers not in range(1, 33):
        raise ValueError("并发数需在 1 到 32 之间")
    with storage.lock(RUNS / "runner.lock"), closing(engine.Queue(root)) as q:
        cfg = q.config()
        if cfg.get("retry_policy") != stages.RETRY_POLICY or cfg["recipe"] != stages.recipe():
            raise ValueError("渲染或评审依赖已变，禁止跨版本续跑")
        if not any(q.count(stage) for stage in ("draw", "prepare", "review", "sheet")):
            describe(q)
            if q.count("fallback") and not q.status()["counts"].get("held"):
                print("已结束，未通过项见 unpassed 目录")
                return 2
            return 0 if q.count("done") == len(cfg["people"]) else 2
        io = stages.Stages(root, cfg["pack"])
        check_environment()
        cli = subprocess.run(
            [shutil.which("codex"), "login", "status"], capture_output=True, timeout=30, check=False
        )
        if cli.returncode:
            raise RuntimeError("请先登录 Codex CLI。未启动生图任务。")
        print(f"评审并发 {workers}，图片和对应指令将发给当前 Codex 账号评审并消耗额度。")
        q.pause_file.unlink(missing_ok=True)

        def drain(*_):
            q.pause_file.touch()

        previous = signal.signal(signal.SIGINT, drain)
        try:
            stages.baseline.gpu_server()
            result = engine.drive(q, io, workers)
        finally:
            signal.signal(signal.SIGINT, previous)
        describe(q)
        print(dict(complete="全部完成", paused="已暂停", attention="存在待处理的挂起项", unpassed="已结束，未通过项见 unpassed 目录")[result])
        return 2 if result in ("attention", "unpassed") else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="独立的人像表情包流水线")
    subs = parser.add_subparsers(dest="command")
    check = subs.add_parser("check", help="离线校验，不发起生图或评审")
    check.add_argument("--full", action="store_true", help="逐一校验权重与输入图的 SHA-256")
    subs.add_parser("install-prompts", help="显式安装 Prompt Lab 的完整定稿")
    create = subs.add_parser("create", help="仅创建批次，冻结输入、规则版本和提示词")
    create.add_argument("name")
    group = create.add_mutually_exclusive_group(required=True)
    group.add_argument("--ids", nargs="+")
    group.add_argument("--all", action="store_true")
    group.add_argument("--files", nargs="+", help="按指定顺序拷贝本地 JPEG 或 PNG 照片到本批次")
    create.add_argument("--first-pass-priority", action="store_true", help="优先处理首版出图和初审")
    create.add_argument(
        "--max-versions", type=int, default=stages.LAST_VERSION, help="可提前挂起，0 表示不提前挂起。第 5 次驳回后始终择优并标注未通过"
    )
    run = subs.add_parser("run", help="启动或续跑，调用本地 GPU 与在线 Codex 视觉评审")
    run.add_argument("name")
    run.add_argument("--reviewers", type=int, default=4)
    pause = subs.add_parser("pause", help="停止领取，等待已开始的任务收尾")
    pause.add_argument("name")
    status = subs.add_parser("status", help="只读查看进度")
    status.add_argument("name")
    status.add_argument("--watch", action="store_true")
    for command, help_text in [
        ("inspect", "查看单图版本、提示词与评审记录"),
        ("retry", "解除某个目标的挂起"),
    ]:
        sub = subs.add_parser(command, help=help_text)
        sub.add_argument("name")
        sub.add_argument("pid")
        sub.add_argument("kind", choices=["neutral", *stages.LABELS, "sheet"])
    a = parser.parse_args(argv)
    if not a.command:
        parser.print_help()
        return 0
    if a.command == "check":
        check_environment(a.full)
        if (stages.DATA / "selected.json").is_file():
            count = len(selection(verify=a.full))
            print(f"入选人像 {count} 张" + ("，权重及输入 SHA-256 通过" if a.full else ""))
        else:
            print("未配置可选人像库。可用 create --files 传入本地 PNG / JPEG。")
        if stages.PACK.is_file():
            print("已安装定稿 " + stages.fingerprint(stages.installed())[:12])
        else:
            print("等待定稿，生成提示词未安装。不能创建新批次。")
        return 0
    if a.command == "install-prompts":
        print("已安装完整定稿 " + stages.install_prompts()[:12])
        return 0
    root = run_folder(a.name, create=a.command == "create")
    if a.command == "create":
        pack = stages.installed()
        if a.files:
            records, paths = external_photos(a.files)
            people = {pid: v["sha256"] for pid, v in records.items()}
        else:
            people = selection(a.ids, verify=True)
        if a.max_versions < 0:
            raise ValueError("版本上限不能为负数")
        stages.recipe()
        root.mkdir(parents=True, exist_ok=False)
        if a.files:
            (root / "sources").mkdir()
            for filename, path in paths.items():
                copied = root / "sources" / filename
                shutil.copyfile(path, copied)
                stages.checked(copied, people[copied.stem])
            storage.write(root / "sources.json", dict(records=records))
        if a.first_pass_priority:
            (root / "FIRST_PASS_PRIORITY").touch()
        with closing(engine.Queue(root)) as q:
            q.create(people, pack, max_versions=a.max_versions)
            print(f"已创建 {a.name}，{len(people)} 人。尚未启动。")
    elif a.command == "run":
        return execute(root, a.reviewers)
    elif a.command == "pause":
        (root / "PAUSE").touch()
        print("已请求暂停。正在处理的任务会收尾。")
    elif a.command == "retry":
        with closing(engine.Queue(root)) as q:
            q.retry(a.pid, a.kind)
        print("已解除挂起。运行批次可继续该目标。")
    else:
        with closing(engine.Queue(root, readonly=True)) as q:
            if a.command == "inspect":
                inspect_job(q, a.pid, a.kind)
            else:
                while True:
                    describe(q)
                    if not a.watch:
                        break
                    time.sleep(5)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except storage.WorkerBusy:
        print("已有调度器运行中，请先检查该批次状态。", file=sys.stderr)
        sys.exit(2)
    except (
        OSError,
        ValueError,
        KeyError,
        RuntimeError,
        sqlite3.Error,
        subprocess.SubprocessError,
    ) as exc:
        print(f"未执行完成。{exc}", file=sys.stderr)
        sys.exit(1)
