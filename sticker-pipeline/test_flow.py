"""Offline contract tests. No prompt files, GPU, real portraits or external calls."""

import copy
import hashlib
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from PIL import Image

import engine
import stages
from reviewer import judge


def fixture_pack():
    template = "TEST[{person}]"
    return {
        "anchor": dict(
            phase="anchor",
            version="fixture",
            status="final",
            model="Qwen/Qwen3-VL-2B-Instruct",
            revision=stages.QWEN_REV,
            description_slot="{person}",
            neutral_prompt=template,
            neutral_prompt_sha256=hashlib.sha256(template.encode()).hexdigest(),
            join="<entire match>. <appearance description>",
            settings=dict(max_new_tokens=125, do_sample=False, max_side=640),
            skin_prefix=dict(
                request="fixture1",
                flags="IGNORECASE",
                prefix_pattern="test-prefix",
                missing_prefix="skip_and_report",
            ),
            appearance=dict(request="fixture2", mode="new_description"),
        ),
        "expressions": dict(
            phase="expression",
            anchor="fixture",
            expressions={
                k: dict(status="final", version="fixture", label=v, prompt="TEST." + k)
                for k, v in stages.LABELS.items()
            },
        ),
    }


class Flow(unittest.TestCase):
    def test_external_photos_keep_bytes_and_use_per_batch_source_order(self):
        import pipeline

        self.enterContext(patch.object(pipeline, "RUNS", self.root / "batchdir"))
        self.enterContext(patch.object(stages, "PACK", self.root / "installed.json"))
        stages.write(stages.PACK, self.pack)
        jpg = self.root / "示例 2.jpeg"
        Image.new("RGB", (64, 72), "#112233").save(jpg)
        png = self.images / "p0001.png"
        pipeline.main(["create", "photos", "--files", str(jpg), str(png), "--first-pass-priority"])
        q = engine.Queue(pipeline.RUNS / "photos", readonly=True)
        self.addCleanup(q.close)
        self.assertEqual(q.config()["max_versions"], 5)
        self.assertEqual(q.config()["people"], {"p0001": stages.sha(jpg), "p0002": stages.sha(png)})
        self.assertTrue((q.root / "FIRST_PASS_PRIORITY").exists())
        io = stages.Stages(q.root, q.config()["pack"])
        for pid, source in q.config()["people"].items():
            path = io.source(dict(pid=pid, source=source))
            self.assertEqual(stages.sha(path), source)
            self.assertEqual(path.parent, q.root / "sources")
        self.assertEqual(stages.read(q.root / "sources.json")["records"]["p0001"]["filename"], jpg.name)
        with self.assertRaises(ValueError):
            pipeline.main(["create", "dup", "--files", str(jpg), str(jpg)])
        self.assertFalse((pipeline.RUNS / "dup").exists())

    def test_stage_timing_includes_failed_calls_and_uses_monotonic_intervals(self):
        self.open()
        self.replies["p0001", "neutral", "v1"] = [TimeoutError("offline")] * 3
        self.assertEqual(self.drive(), "attention")
        entries = [
            json.loads(s) for s in (self.db.root / "timings.jsonl").read_text("utf-8").splitlines()
        ]
        self.assertEqual([e["stage"] for e in entries], ["prepare", "draw", "review", "review", "review"])
        self.assertEqual(sum(e["result"] == "error" for e in entries), 3)
        self.assertTrue(all(e["end"] >= e["start"] for e in entries))

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.images = self.root / "inputs"
        self.images.mkdir()
        self.people = {}
        for n in range(1, 5):
            pid = f"p{n:04d}"
            img = self.images / (pid + ".png")
            Image.new("RGBA", (60, 80), (n, 128, 200, 255)).save(img)
            self.people[pid] = stages.sha(img)
        self.pack = fixture_pack()
        self.draws, self.calls, self.seeds = [], [], {}
        self.replies = {}
        self.lock = threading.Lock()
        self.concurrent = {"neutral": 0, "expression": 0}
        self.peaks = self.concurrent.copy()
        self.setup_patches()

    def setup_patches(self):
        self.original_invoke = judge.invoke
        self.enterContext(patch.object(stages.render, "generate", self.draw))
        self.enterContext(patch.object(judge, "invoke", self.invoke))
        self.enterContext(
            patch.object(
                stages.Captioner,
                "ask",
                lambda _, image, q, settings: (
                    "TEST-prefix something" if q == "fixture1" else "a b c d e f"
                ),
            )
        )

    def open(self, n=1, **kw):
        self.db = engine.Queue(self.root / "trial")
        self.addCleanup(self.db.close)
        self.db.create(dict(list(self.people.items())[:n]), self.pack, **kw)
        self.io = stages.Stages(self.db.root, self.pack, self.images)

    def draw(self, qa, source, anchor, kind, prompt, folder, *, revision, noise_seed):
        assert (anchor is None) == (kind == "neutral")
        assert qa == stages.QA
        self.draws.append((source.stem, kind, revision, prompt, anchor))
        self.seeds[source.stem,kind,revision] = noise_seed
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (kind + ".png")
        color = (int(source.stem[1:]), revision, list(stages.LABELS).index(kind) if anchor else 99)
        Image.new("RGB", (768, 768), color).save(path)
        return path

    def invoke(self, rows, prompt, schema, scratch):
        self.assertEqual(len(rows), 1)
        r = rows[0]
        pid, kind, rev = r["key"].split("/")
        neutral = kind == "neutral"
        stage = "neutral" if neutral else "expression"
        self.assertEqual(len(r["images"]), 2 if neutral else 3)
        self.assertTrue(all(p.is_file() and pid in p.parts for p in r["images"]))
        self.assertIn("同阶段人工校准", prompt)
        if not neutral:
            self.assertEqual(r["plan"], self.io.rules["emotions/" + kind + ".json"]["plan"])
        with self.lock:
            self.concurrent[stage] += 1
            self.peaks[stage] = max(self.concurrent[stage], self.peaks[stage])
            self.calls.append(r)
            scripted = self.replies.get((pid, kind, rev), [])
            reply = scripted.pop(0) if scripted else "pass"
        try:
            time.sleep(getattr(self, "latency", 0.005))
            if isinstance(reply, Exception):
                raise reply
            fix = ("local replacement for " + pid + " " + kind + " " + rev) if reply == "fail" else ""
            fix = [dict(part="identity",old="",new="Visible freckles "+rev)] if fix else []
            v = dict(
                key=r["key"],
                verdict=reply,
                evidence="test evidence",
                inherited="",
                issues=["identity"] if fix else [],
                fix=fix,
                lesson="",
                delta=dict(topic="", title="", baseline="", why="", level="local"),
            )
            if not neutral:
                checks = {k: dict(ok=True, evidence="test check") for k in judge.VISUAL_KEYS}
                checks.update(count=(r["plan"]["limits"] or [0])[0], drops=0)
                if reply == "fail":
                    checks["identity"]["ok"] = False
                if reply == "conflict":
                    v["verdict"] = "pass"
                    checks["identity"]["ok"] = False
                v["checks"] = checks
            return {"reviews": [v]}
        finally:
            with self.lock:
                self.concurrent[stage] -= 1

    def drive(self, workers=4):
        return engine.drive(self.db, self.io, workers, delay=0.01, quiet=True)

    def test_fanout_repairs_are_local_and_use_one_approved_anchor(self):
        self.open(2)
        self.replies = {
            ("p0001", "neutral", "v1"): ["fail"],
            ("p0001", "happy", "v1"): ["fail"],
            ("p0002", "crying", "v1"): ["unsure", "pass"],
            ("p0002", "angry", "v1"): ["conflict", "pass"],
        }
        self.assertEqual(self.drive(), "complete")
        self.assertEqual(len(self.draws), 34)
        self.assertEqual(len(self.calls), 36)
        self.assertEqual(self.pack, fixture_pack())
        for pid, kind, rev, prompt, anchor in self.draws:
            if rev == 2:
                expected = "TEST[TEST-prefix. a b c d e f. Visible freckles v1.]" if not anchor else "TEST."+kind+". Visible freckles v1."
                self.assertEqual(prompt, expected)
            elif anchor:
                self.assertEqual(prompt, "TEST." + kind)
            else:
                self.assertEqual(prompt, "TEST[TEST-prefix. a b c d e f]")
            if anchor:
                self.assertEqual(anchor.parent.name, "v2" if pid == "p0001" else "v1")
                self.assertIn(pid, anchor.parts)
        for pid in ("p0001", "p0002"):
            out = self.db.root / "completed" / pid
            with Image.open(out / (pid + "_4x4.png")) as im:
                self.assertEqual(im.size, (2082, 2282))
            m = stages.read(out / "manifest.json")
            self.assertEqual(len(m["expressions"]), 15)
            self.assertEqual(m["sheet_sha256"], stages.sha(out / (pid + "_4x4.png")))
        self.assertEqual(self.drive(), "complete")
        self.assertEqual(len(self.draws), 34)

    def test_continuous_parallel_agents_both_stages(self):
        self.open(4)
        self.latency = 0.26
        self.assertEqual(self.drive(3), "complete")
        for peak in self.peaks.values():
            self.assertGreaterEqual(peak, 2)
            self.assertLessEqual(peak, 3)

    def test_only_failing_target_is_parked_and_retry_is_resumable(self):
        self.open(2, max_versions=2)
        for rev in ("v1", "v2"):
            self.replies["p0001", "happy", rev] = ["fail"]
        self.assertEqual(self.drive(), "attention")
        self.assertFalse((self.db.root / "completed/p0001").exists())
        self.assertTrue((self.db.root / "completed/p0002/p0002_4x4.png").exists())
        self.assertEqual(len(self.draws), 33)
        self.db.retry("p0001", "happy")
        self.assertEqual(self.drive(), "complete")
        self.assertEqual(len(self.draws), 34)

    def test_five_fails_release_marked_anchor_and_expressions_without_sixth_draw(self):
        self.open(2, max_versions=5)
        for pid, kind in (("p0001", "neutral"), ("p0002", "angry")):
            for i in range(1, 6):
                self.replies[pid, kind, "v"+str(i)] = ["fail"]
        calls = []
        def critic(rows, prompt, schema, scratch):
            if "rev" not in schema["properties"]:
                return self.invoke(rows, prompt, schema, scratch)
            calls.append(len(rows[0]["images"]))
            return {"rev": 2, "evidence": "表意清晰，但衣领还不符"}
        with patch.object(judge, "invoke", critic):
            self.assertEqual(self.drive(), "unpassed")
        self.assertCountEqual(calls, [6, 7])
        self.assertEqual(max(row[2] for row in self.draws), 5)
        self.assertEqual(len([row for row in self.draws if row[0] == "p0001"]), 20)
        self.assertEqual(self.db.count("fallback"), 2)
        self.assertEqual(self.db.count("approved"), 30)
        self.assertEqual(self.db.count("done"),2)
        meta = stages.read(self.db.root / "unpassed/p0001/sheet/manifest.json")
        self.assertEqual(meta["unpassed"],["neutral"])
        self.assertEqual(meta["anchor_version"],2)
        self.assertTrue(all(r[4].parent.name=="v2" for r in self.draws if r[0]=="p0001" and r[4]))
        for pid,kind in (("p0001","neutral"),("p0002","angry")):
            a,b,c,d,e = [self.seeds[pid,kind,v] for v in range(1,6)]
            self.assertEqual([a,b,c], [a]*3)
            self.assertNotEqual(c,d)
            self.assertEqual(d,e)
        self.assertFalse((self.db.root / "completed").exists())
        unpassed = self.db.root / "unpassed"
        for pid,kind in (("p0001","neutral"),("p0002","angry")):
            folder = unpassed / pid / kind
            record = stages.read(folder / "selection.json")
            self.assertEqual((record["rev"],record["status"]), (2,"未通过"))
            self.assertEqual((folder / record["image"]).read_bytes(),
                             (self.db.root/"items"/pid/kind/"v2"/(kind+".png")).read_bytes())
        sheet = unpassed/"p0002"/"sheet"
        self.assertTrue((sheet/"p0002_4x4.png").is_file())
        meta = stages.read(sheet/"manifest.json")
        self.assertEqual(meta["unpassed"],["angry"])
        self.assertEqual(meta["expressions"]["angry"]["version"],2)
        self.assertEqual(meta["expressions"]["angry"]["status"],"未通过")

    def test_selection_retries_only_comparison_and_does_not_lose_the_fifth_vote(self):
        self.open()
        for i in range(1,6):
            self.replies["p0001","neutral","v"+str(i)] = ["fail"]
        def critic(rows, prompt, schema, scratch):
            if "rev" in schema["properties"]:
                raise TimeoutError("offline")
            return self.invoke(rows, prompt, schema, scratch)
        with patch.object(judge,"invoke",critic):
            self.assertEqual(self.drive(),"attention")
        self.assertEqual(len(self.calls),5)
        self.db.retry("p0001","neutral")
        def recovered(rows,prompt,schema,scratch):
            if "rev" in schema["properties"]:
                return {"rev":5,"evidence":"细节接近，眼镜仍缺失"}
            return self.invoke(rows,prompt,schema,scratch)
        with patch.object(judge,"invoke",recovered):
            self.assertEqual(self.drive(),"unpassed")
        self.assertEqual(len(self.draws),20)
        self.assertEqual(self.db.count("fallback"),1)
        self.assertEqual(self.db.count("approved"),15)
        self.assertEqual(self.db.db.execute("SELECT count(*) FROM events WHERE action='fail'").fetchone()[0],5)

    def test_technical_failure_does_not_redraw_or_release_children(self):
        self.open(2)
        self.replies["p0001", "neutral", "v1"] = [TimeoutError("offline")] * 3
        self.assertEqual(self.drive(), "attention")
        self.assertEqual([r[1] for r in self.draws if r[0] == "p0001"], ["neutral"])
        self.assertTrue((self.db.root / "completed/p0002").exists())
        self.db.retry("p0001", "neutral")
        self.assertEqual(self.drive(), "complete")
        self.assertEqual(len(self.draws), 32)

    def test_interruption_requeues_exact_version_and_pause_preserves_review(self):
        self.open()
        self.db.claim("prepare")
        self.db.close()
        self.db = engine.Queue(self.root / "trial")
        self.addCleanup(self.db.close)
        original = self.io.draw

        def interrupt(job):
            result = original(job)
            self.db.pause_file.touch()
            return result

        with patch.object(self.io, "draw", interrupt):
            self.assertEqual(self.drive(), "paused")
        self.assertEqual(len(self.calls), 0)
        self.db.pause_file.unlink()
        self.assertEqual(self.drive(), "complete")
        self.assertEqual(len(self.draws), 16)

    def test_tampered_candidate_not_sent(self):
        self.open()
        original = self.io.draw

        def corrupt(job):
            result = original(job)
            self.io.path(job).write_bytes(b"tampered")
            return result

        with patch.object(self.io, "draw", corrupt):
            self.assertEqual(self.drive(), "attention")
        self.assertFalse(self.calls)
        self.assertFalse((self.db.root / "completed/p0001").exists())

    def test_no_trial_missing_or_mismatched_templates(self):
        stages.validate_pack(self.pack)
        for mode in ("trial", "missing", "hash", "anchor", "wrong_label"):
            pack = copy.deepcopy(self.pack)
            e = pack["expressions"]
            if mode == "trial":
                e["expressions"]["happy"]["status"] = "trial"
            if mode == "missing":
                del e["expressions"]["angry"]
            if mode == "hash":
                pack["anchor"]["neutral_prompt"] += "x"
            if mode == "anchor":
                e["anchor"] = "unknown"
            if mode == "wrong_label":
                e["expressions"]["upset"]["label"] = "委屈"
            with self.assertRaises(ValueError, msg=mode):
                stages.validate_pack(pack)

    def test_create_is_offline_and_snapshots_only_explicitly_installed_pack(self):
        import pipeline

        data = self.root / "selected.json"
        data.write_text(json.dumps([dict(id=p, sha256=h) for p, h in self.people.items()]), "utf-8")
        self.enterContext(patch.object(pipeline, "RUNS", self.root / "runs"))
        self.enterContext(patch.object(stages, "DATA", self.root))
        self.enterContext(patch.object(stages, "PACK", self.root / "installed.json"))
        self.enterContext(patch.object(stages, "LAB", self.root / "lab"))
        args = ["create", "demo", "--ids", "p0002", "p0001", "--max-versions", "5"]
        with self.assertRaisesRegex(ValueError, "尚未安装"):
            pipeline.main(args)
        self.assertFalse((pipeline.RUNS / "demo").exists())
        for k, f in (("anchor", "anchor-final.json"), ("expressions", "expressions-final.json")):
            stages.write(stages.LAB / "templates" / f, self.pack[k])
        pipeline.main(["install-prompts"])
        pipeline.main(args)
        stages.PACK.unlink()
        q = engine.Queue(pipeline.RUNS / "demo", readonly=True)
        self.addCleanup(q.close)
        self.assertEqual(q.config()["pack"], self.pack)
        self.assertEqual(list(q.config()["people"]), ["p0002", "p0001"])
        self.assertEqual(q.config()["max_versions"], 5)
        self.assertEqual(q.status()["counts"], {"prepare": 2})
        with self.assertRaises(ValueError):
            pipeline.main(["status", "../demo"])
        pipeline.main(["pause", "demo"])
        self.assertTrue(q.pause_file.exists())
        self.assertFalse(self.draws or self.calls)

    def test_unsure_is_a_new_review_of_the_same_pixels_not_an_approval(self):
        self.open()
        self.replies["p0001", "neutral", "v1"] = ["unsure"] * 3
        self.assertEqual(self.drive(), "attention")
        self.assertEqual(len(self.draws), 1)
        self.assertEqual(len(self.calls), 3)
        self.assertEqual([r["recheck"] for r in self.calls], [None, 1, 2])
        self.assertFalse((self.db.root / "completed").exists())

    def test_assembly_rejects_modified_approved_pixels(self):
        self.open()
        original = self.io.sheet

        def tamper(job):
            self.io.path(job["tiles"][0]).write_bytes(b"bad")
            return original(job)

        with patch.object(self.io, "sheet", tamper):
            self.assertEqual(self.drive(), "attention")
        self.assertEqual(self.db.status()["counts"]["approved"], 16)
        self.assertFalse((self.db.root / "completed/p0001").exists())

    def test_scoped_repair_keeps_outer_template(self):
        h = self.pack["expressions"]["expressions"]["happy"]
        h.update(prompt="PREFIX-Blue eyes.-SUFFIX", action="Blue eyes.")
        self.open()
        v=dict(issues=["identity"], edits=[dict(part="eyes",old="Blue eyes",new="Brown eyes")])
        self.assertEqual(self.io.repair({"kind":"happy","prompt":h["prompt"]},v),"PREFIX-Brown eyes.-SUFFIX")

    def test_rule_drift_is_caught_before_sending_any_images(self):
        self.open()
        with patch.object(judge, "AUDIT", judge.AUDIT + "drift"):
            with self.assertRaisesRegex(ValueError, "评审指令"):
                self.drive()
        self.assertFalse(self.draws or self.calls)

    def test_slow_anchor_does_not_delay_another_persons_finished_sheet(self):
        self.open(2)
        real_review = self.io.review
        complete = threading.Event()
        real_sheet = self.io.sheet

        def delay_one(j):
            if j["pid"] == "p0001" and j["kind"] == "neutral":
                if not complete.wait(10):
                    raise TimeoutError("shared queue blocked")
            return real_review(j)

        def sheet(j):
            out = real_sheet(j)
            if j["pid"] == "p0002":
                complete.set()
            return out

        with patch.object(self.io, "sheet", sheet), patch.object(self.io, "review", delay_one):
            self.assertEqual(self.drive(2), "complete")
        self.assertTrue(complete.is_set())
        self.assertEqual(self.calls[16]["key"], "p0001/neutral/v1")
        self.assertEqual(
            self.db.db.execute("select count(*) from events where action='error'").fetchone()[0], 0
        )

    def test_repeated_rejection_goes_to_the_back_of_its_lane(self):
        self.open(4)
        for i in range(1, 5):
            self.replies["p0001", "neutral", f"v{i}"] = ["fail"]
        self.assertEqual(self.drive(3), "complete")
        p1_versions = [j[2] for j in self.draws if j[0:2] == ("p0001", "neutral")]
        self.assertEqual(p1_versions, list(range(1, 6)))
        self.assertTrue(
            any(
                j[1] != "neutral" and j[0] != "p0001"
                for j in self.draws[
                    : next(i for i, j in enumerate(self.draws) if j[:3] == ("p0001", "neutral", 5))
                ]
            )
        )

    def test_manual_retry_is_available_while_other_jobs_are_running(self):
        self.open(2)
        j = self.db.claim("prepare")
        self.db.problem(j, stages.MissingPrefix("test"), 1)
        with stages.storage.lock(self.db.root / "run.lock"):
            self.db.retry("p0001", "neutral")
        self.assertEqual(self.db.claim("prepare")["pid"], "p0001")

    def test_large_queue_limits_new_people_without_counting_parked_repairs(self):
        self.open()
        with self.db.db as c:
            c.execute("UPDATE jobs SET stage='approved',photo='photo',digest='anchor'")
            j = c.execute("SELECT * FROM jobs").fetchone()
            for k in stages.LABELS:
                self.db.child(j, k, "TEST")
        self.assertFalse(self.db.can_prepare(1))
        with self.db.db as c:
            c.execute("UPDATE jobs SET held=1 WHERE stage='draw'")
        self.assertTrue(self.db.can_prepare(1))

    def test_codex_command_uses_isolated_dirs_and_only_its_own_images(self):
        from types import SimpleNamespace

        self.open()
        calls = []
        context = threading.local()

        def dispatch(rows, prompt, schema, scratch):
            context.rows = rows
            context.schema = schema
            return self.original_invoke(rows, prompt, schema, scratch)

        def offline(args, **kw):
            images = [Path(args[n + 1]) for n, x in enumerate(args) if x == "-i"]
            self.assertEqual(images, context.rows[0]["images"])
            self.assertEqual(args[args.index("--sandbox") + 1], "read-only")
            self.assertIn("--ephemeral", args)
            self.assertEqual(kw["cwd"].parent, self.db.root / "scratch")
            self.assertEqual(stages.read(Path(args[args.index("--output-schema") + 1])), context.schema)
            calls.append(kw["cwd"])
            answer = self.invoke(context.rows, kw["input"].decode(), context.schema, kw["cwd"])
            Path(args[args.index("-o") + 1]).write_text(json.dumps(answer), encoding="utf-8")
            return SimpleNamespace(returncode=0)

        with patch.object(judge.subprocess, "run", offline), patch.object(judge, "invoke", dispatch):
            self.assertEqual(self.drive(), "complete")
        self.assertEqual(len(set(calls)), 16)
        self.assertFalse(any(d.exists() for d in calls))
