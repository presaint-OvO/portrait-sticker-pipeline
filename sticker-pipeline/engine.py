"""Single durable scheduler, independent render, review, caption and export pools."""

from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from contextlib import ExitStack
import json
from pathlib import Path
import re
import sqlite3
import time
import threading

import stages
from stages import LABELS, fingerprint, storage

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE config(body TEXT NOT NULL, digest TEXT NOT NULL);
CREATE TABLE jobs(
 id INTEGER PRIMARY KEY, pid TEXT NOT NULL, kind TEXT NOT NULL, rev INTEGER NOT NULL,
 source TEXT NOT NULL, photo TEXT, parent_sha TEXT, parent_rev INTEGER, prompt TEXT, digest TEXT,
 stage TEXT NOT NULL CHECK(stage IN ('prepare','draw','review','pick','sheet','approved','rejected','fallback','done')),
 enqueued INTEGER NOT NULL DEFAULT (wall_ns()), active INTEGER DEFAULT 0, held INTEGER DEFAULT 0, due REAL DEFAULT 0,
 errors INTEGER DEFAULT 0, unsure INTEGER DEFAULT 0, reason TEXT DEFAULT '',
 UNIQUE(pid,kind,rev),
 CHECK(kind='neutral' OR (parent_sha IS NOT NULL AND parent_rev IS NOT NULL))
);
CREATE UNIQUE INDEX one_pass ON jobs(pid,kind) WHERE stage IN ('approved','fallback');
CREATE TRIGGER stamp_queue AFTER UPDATE OF stage,errors,unsure ON jobs
WHEN NEW.stage<>OLD.stage OR NEW.errors>OLD.errors OR NEW.unsure>OLD.unsure
BEGIN UPDATE jobs SET enqueued=wall_ns() WHERE id=NEW.id; END;
CREATE INDEX ready ON jobs(stage,held,active,id);
CREATE TABLE events(seq INTEGER PRIMARY KEY, job INTEGER REFERENCES jobs(id),
 at TEXT DEFAULT CURRENT_TIMESTAMP, stage TEXT, action TEXT, data TEXT);
CREATE INDEX job_log ON events(job,seq);
CREATE TABLE specs(version TEXT PRIMARY KEY,spec TEXT NOT NULL);
CREATE TRIGGER approved_parent BEFORE INSERT ON jobs
WHEN NEW.kind!='neutral' AND NOT EXISTS(
 SELECT 1 FROM jobs j WHERE j.pid=NEW.pid AND j.kind='neutral' AND j.stage IN ('approved','fallback')
 AND j.rev=NEW.parent_rev AND j.digest=NEW.parent_sha AND j.source=NEW.source AND j.photo=NEW.photo)
BEGIN SELECT RAISE(ABORT,'Missing released anchor'); END;
"""


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class Queue:
    def __init__(self, root, *, readonly=False):
        self.root = Path(root).resolve()
        if not readonly:
            self.root.mkdir(parents=True, exist_ok=True)
        self.pause_file = self.root / "PAUSE"
        path = self.root / "queue.sqlite3"
        self.db = sqlite3.connect(
            path.as_uri() + "?mode=ro" if readonly else path, uri=readonly, timeout=15
        )
        self.db.row_factory = sqlite3.Row
        self.db.create_function("wall_ns", 0, time.time_ns)
        self.db.execute("PRAGMA foreign_keys=ON")
        self.turn = {"draw": 0, "review": 0}

    def close(self):
        self.db.close()

    def create(self, people, pack, *, max_versions=0):
        if type(max_versions) != int or max_versions < 0:
            raise ValueError("版本上限需为非负整数")
        if not people or any(
            not re.fullmatch(r"p[0-9]{4}", pid) or not re.fullmatch("[0-9a-f]{64}", s)
            for pid, s in people.items()
        ):
            raise ValueError("输入编号或摘要无效")
        stages.validate_pack(pack)
        cfg = dict(people=people, pack=pack, max_versions=max_versions, recipe=stages.recipe(), retry_policy=stages.RETRY_POLICY)
        self.db.executescript(SCHEMA)
        with self.db as c:
            c.execute("INSERT INTO config VALUES(?,?)", (encode(cfg), fingerprint(cfg)))
            c.executemany(
                "INSERT INTO jobs(pid,source,kind,rev,stage) VALUES(?,?,'neutral',1,'prepare')",
                people.items(),
            )
        storage.write(
            self.root / "batch.json",
            dict(
                people=people,
                prompts=fingerprint(pack), retry_policy=stages.RETRY_POLICY,
                rules=stages.read(stages.ROOT / "review-lock.json")["rules"],
                max_versions=max_versions,
            ),
        )

    def config(self):
        row = self.db.execute("SELECT * FROM config").fetchone()
        config = json.loads(row["body"])
        if fingerprint(config) != row["digest"]:
            raise ValueError("批次配置已变化")
        return config

    def event(self, j, action, data=None):
        self.db.execute(
            "INSERT INTO events(job,stage,action,data) VALUES(?,?,?,?)",
            (j["id"], j["stage"], action, encode(data)),
        )

    def reset(self):
        # Called only while owning the per-batch OS lock. The attempt and pixels stay put.
        with self.db as c:
            for j in c.execute("SELECT * FROM jobs WHERE active=1").fetchall():
                self.event(j, "interrupted")
            c.execute("UPDATE jobs SET active=0 WHERE active=1")

    def retry(self, pid, kind):
        with self.db as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute(
                "SELECT * FROM jobs WHERE held=1 AND pid=? AND kind=?", (pid, kind)
            ).fetchone()
            if row is None:
                raise ValueError("该目标没有挂起的任务")
            c.execute("UPDATE jobs SET held=0,errors=0,unsure=0,reason='',due=0 WHERE id=?", (row["id"],))
            self.event(row, "retry")

    def count(self, stage):
        # Comparison tasks share the review pool and its concurrency limit.
        if stage == "review":
            return self.db.execute("SELECT COUNT(*) FROM jobs WHERE stage IN ('review','pick') AND held=0").fetchone()[0]
        return self.db.execute("SELECT COUNT(*) FROM jobs WHERE stage=? AND held=0", (stage,)).fetchone()[
            0
        ]

    def can_prepare(self, workers):
        # A burst of approvals creates 15 tasks per person. Keep the window small,
        # regardless of how long isolated retries remain in cooldown.
        waiting = self.db.execute(
            """SELECT COUNT(*) FROM jobs
                WHERE stage='draw' AND held=0 AND rev=1 AND due<=?""",
            (time.time(),),
        ).fetchone()[0]
        return waiting < max(1, workers) * len(LABELS)

    def claim(self, stage):
        # Keep FIFO and lane rotation. Benchmarks can time all first attempts before repairs.
        sql = "SELECT * FROM jobs WHERE stage=? AND active=0 AND held=0 AND due<=?"
        args = (stage, time.time())
        if stage == "review":
            sql = sql.replace("stage=?", "stage IN (?, 'pick')")
        if stage in self.turn:
            bucket = "(CASE WHEN kind='neutral' THEN 0 ELSE 1 END + CASE WHEN rev>1 THEN 2 ELSE 0 END)"
            priority = "(rev>1)," if (self.root / "FIRST_PASS_PRIORITY").exists() else ""
            row = self.db.execute(
                sql + " ORDER BY " + priority + "((" + bucket + "-?+4)%4),id LIMIT 1",
                (*args, self.turn[stage]),
            ).fetchone()
            if row is not None:
                lane = int(row["kind"] != "neutral") + 2 * int(row["rev"] > 1)
                self.turn[stage] = (lane + 1) % 4
        else:
            row = self.db.execute(sql + " ORDER BY id LIMIT 1", args).fetchone()
        if row is None:
            return None
        job = dict(row)
        if job["stage"] == "pick":
            job["candidates"] = [dict(r) for r in self.db.execute(
                """SELECT * FROM jobs WHERE pid=? AND kind=? AND parent_sha IS ? AND parent_rev IS ?
                AND (stage='rejected' OR id=?) ORDER BY rev""",
                (row["pid"], row["kind"], row["parent_sha"], row["parent_rev"], row["id"]),
            )]
        elif stage == "review":
            job["previous_prompts"] = [r[0] for r in self.db.execute(
                "SELECT prompt FROM jobs WHERE pid=? AND kind=? AND rev<? ORDER BY rev",
                (row["pid"],row["kind"],row["rev"]),
            )]
            job["first_prompt"] = (job["previous_prompts"] or [job["prompt"]])[0]
            past = self.db.execute(
                """SELECT e.data FROM events e JOIN jobs j ON e.job=j.id
                WHERE j.pid=? AND j.kind=? AND e.action='fail' AND j.rev<?
                ORDER BY e.seq DESC LIMIT 4""",
                (row["pid"], row["kind"], row["rev"]),
            )
            job["prior"] = [dict(last_fix=json.loads(p[0])["review"]["fix"], human="") for p in past]
        if stage == "sheet":
            passed = [
                dict(r)
                for r in self.db.execute(
                    "SELECT * FROM jobs WHERE pid=? AND stage IN ('approved','fallback')", (row["pid"],)
                )
            ]
            job["tiles"] = [r for r in passed if r["kind"] != "neutral"]
            job["neutral"] = next(r for r in passed if r["kind"] == "neutral")
        with self.db as c:
            c.execute("UPDATE jobs SET active=1 WHERE id=?", (row["id"],))
            self.event(job, "started")
        return job

    def child(self, j, kind, prompt, stage="draw"):
        self.db.execute(
            """INSERT INTO jobs(pid,source,photo,parent_sha,parent_rev,kind,rev,prompt,stage)
            VALUES(?,?,?,?,?,?,1,?,?)""",
            (j["pid"], j["source"], j["photo"], j["digest"], j["rev"], kind, prompt, stage),
        )

    def reviewed(self, j, out, config, delay):
        c = self.db
        verdict = out["review"]["verdict"]
        c.execute("INSERT OR IGNORE INTO specs VALUES(?,?)", (out["version"], out["spec"]))
        self.event(j, verdict, {k: v for k, v in out.items() if k != "spec"})
        if verdict == "unsure":
            n = j["unsure"] + 1
            c.execute(
                "UPDATE jobs SET unsure=?,held=?,reason=?,due=? WHERE id=?",
                (n, n >= 3, "连续存疑，需复核" if n >= 3 else "独立复评", time.time() + delay, j["id"]),
            )
            return "unsure"
        if verdict == "fail":
            # Only a distinct version with a definitive fail counts. A comparison
            # failure retries the comparison, never the render or the original vote.
            if j["rev"] >= stages.LAST_VERSION:
                c.execute("UPDATE jobs SET stage='pick' WHERE id=?", (j["id"],))
                return "fail"
            if not out["next_prompt"]:
                raise ValueError("驳回缺少修正指令")
            c.execute("UPDATE jobs SET stage='rejected' WHERE id=?", (j["id"],))
            limit = config["max_versions"]
            held = bool(limit and j["rev"] % limit == 0)
            # Cool down persistent failures. They never monopolize the head of a lane.
            pause = min(300, delay * 2 ** min(10, j["rev"] - 1))
            c.execute(
                """INSERT INTO jobs(pid,source,photo,parent_sha,parent_rev,kind,rev,prompt,stage,held,reason,due)
                VALUES(?,?,?,?,?,?,?,?,'draw',?,?,?)""",
                (
                    j["pid"],
                    j["source"],
                    j["photo"],
                    j["parent_sha"],
                    j["parent_rev"],
                    j["kind"],
                    j["rev"] + 1,
                    out["next_prompt"],
                    held,
                    "达到本轮版本上限" if held else "",
                    time.time() + pause,
                ),
            )
            return "fail"
        if verdict != "pass":
            raise ValueError("评审未给出有效结论")
        c.execute("UPDATE jobs SET stage='approved' WHERE id=?", (j["id"],))
        self.release(j, config)
        return "pass"

    def release(self, j, config):
        c = self.db
        if j["kind"] == "neutral":
            prompts = config["pack"]["expressions"]["expressions"]
            for kind in LABELS:
                self.child(j, kind, prompts[kind]["prompt"])
        else:
            passed = {
                r[0]
                for r in c.execute(
                    """SELECT kind FROM jobs WHERE pid=? AND stage IN ('approved','fallback')
                    AND parent_sha=? AND parent_rev=?""",
                    (j["pid"], j["parent_sha"], j["parent_rev"]),
                )
            }
            if passed == set(LABELS):
                anchor = c.execute(
                    "SELECT * FROM jobs WHERE pid=? AND kind='neutral' AND stage IN ('approved','fallback')", (j["pid"],)
                ).fetchone()
                self.child(anchor, "sheet", None, "sheet")

    def finish(self, j, out, config, delay):
        with self.db as c:
            if not c.execute(
                """UPDATE jobs SET active=0,errors=0,due=0,reason=''
                   WHERE id=? AND stage=? AND active=1""",
                (j["id"], j["stage"]),
            ).rowcount:
                raise RuntimeError("重复或过期任务结果")
            if j["stage"] == "review":
                return self.reviewed(j, out, config, delay)
            if j["stage"] == "pick":
                best = next(r for r in j["candidates"] if r["rev"] == out["rev"])
                if out["status"] != "未通过" or out["sha256"] != best["digest"]:
                    raise ValueError("择优结果与驳回版本不一致")
                c.execute("UPDATE jobs SET stage='rejected' WHERE id=?", (j["id"],))
                c.execute("UPDATE jobs SET stage='fallback',reason=? WHERE id=?", ("未通过 · "+out["evidence"], best["id"]))
                self.event(j, "selected", out)
                self.release(best, config)
                return f"最佳 v{best['rev']}（未通过）"
            if j["stage"] == "prepare":
                c.execute(
                    "UPDATE jobs SET stage='draw',prompt=?,photo=? WHERE id=?",
                    (out["prompt"], out["photo"], j["id"]),
                )
            else:
                target = "review" if j["stage"] == "draw" else "done"
                c.execute("UPDATE jobs SET stage=?,digest=? WHERE id=?", (target, out["digest"], j["id"]))
            self.event(j, "ok", out)
            return "ok"

    def problem(self, j, exc, delay):
        errors = j["errors"] + 1
        hold = errors >= 3 or isinstance(exc, stages.MissingPrefix)
        message = f"{type(exc).__name__}: {exc}"[:500]
        with self.db as c:
            c.execute(
                """UPDATE jobs SET active=0,errors=?,held=?,due=?,reason=? WHERE id=?""",
                (errors, hold, time.time() + delay * 2**errors, message, j["id"]),
            )
            self.event(j, "error", message)
        return ("held " if hold else "retry ") + message

    def status(self):
        counts = {
            r[0]: r[1]
            for r in self.db.execute("""SELECT CASE WHEN held THEN 'held' ELSE stage END AS state,
                  COUNT(*) FROM jobs GROUP BY state""")
        }
        details = [
            dict(r)
            for r in self.db.execute("""SELECT pid,kind,rev,stage,active,held,reason FROM jobs
                 WHERE held OR active ORDER BY id""")
        ]
        return dict(
            counts=counts,
            details=details,
            paused=self.pause_file.exists(),
            total=self.db.execute(
                "SELECT count(*) FROM jobs WHERE stage='prepare' OR (kind='neutral' AND rev=1)"
            ).fetchone()[0],
        )


_log_lock = threading.Lock()


def timed_call(operation, job, root):
    """Observe real worker execution on a monotonic clock, including failed requests."""
    record = {k: job[k] for k in ("id", "pid", "kind", "rev", "stage", "unsure", "errors")}
    record.update(
        thread=threading.current_thread().name, wall=time.time_ns(), start=time.perf_counter_ns()
    )
    record.update(enqueued=job.get("enqueued",record["wall"]), due=job.get("due",0), calls=[])
    token = stages.judge.call_times.set(record["calls"])
    try:
        out = operation(job)
        if "seed" in out:
            record["seed"] = out["seed"]
        record["result"] = out.get("review", {}).get("verdict", "ok")
        return out
    except Exception as exc:
        record["result"] = "error"
        record["error"] = type(exc).__name__
        raise
    finally:
        stages.judge.call_times.reset(token)
        record.update(end=time.perf_counter_ns(), wall_end=time.time_ns())
        with _log_lock, (root / "timings.jsonl").open("a", encoding="utf-8") as file:
            print(encode(record), file=file)


def drive(queue, io, workers, *, delay=2.0, quiet=False):
    if not 1 <= workers <= 32:
        raise ValueError("评审并发数可设置为 1 到 32")
    with storage.lock(queue.root / "run.lock"), ExitStack() as stack:
        config = queue.config()
        if config.get("retry_policy") != stages.RETRY_POLICY or config["pack"] != io.pack or config["recipe"] != stages.recipe():
            raise ValueError("运行依赖与批次快照不一致，不能混用不同版本")
        queue.reset()
        capacity = {"review": workers, "sheet": 1, "draw": 1, "prepare": 1}
        pools = {
            s: stack.enter_context(ThreadPoolExecutor(n, thread_name_prefix=s))
            for s, n in capacity.items()
        }
        inflight = {}
        while True:
            for future, j in list(inflight.items()):
                if not future.done():
                    continue
                del inflight[future]
                try:
                    out = future.result()
                except Exception as exc:
                    outcome = queue.problem(j, exc, delay)
                else:
                    outcome = queue.finish(j, out, config, delay)
                if not quiet:
                    print(
                        f"{time.strftime('%H:%M:%S')} {j['pid']} {j['kind']} v{j['rev']} {j['stage']} {outcome}",
                        flush=True,
                    )
            if not queue.pause_file.exists():
                for stage, n in capacity.items():
                    if stage == "draw" and queue.count("review") >= 3 * workers:
                        has_first = (queue.root / "FIRST_PASS_PRIORITY").exists() and queue.db.execute(
                            "SELECT 1 FROM jobs WHERE stage='draw' AND held=0 AND rev=1 AND due<=? LIMIT 1",
                            (time.time(),),
                        ).fetchone()
                        if (
                            not has_first
                            or queue.db.execute(
                                "SELECT count(*) FROM jobs WHERE stage='review' AND held=0 AND rev=1"
                            ).fetchone()[0]
                            >= 3 * workers
                        ):
                            continue
                    if stage == "prepare" and not queue.can_prepare(workers):
                        continue
                    available = n - sum(("review" if j["stage"] == "pick" else j["stage"]) == stage for j in inflight.values())
                    for _ in range(available):
                        job = queue.claim(stage)
                        if not job:
                            break
                        inflight[pools[stage].submit(timed_call, getattr(io, job["stage"]), job, queue.root)] = (
                            job
                        )
            if inflight:
                wait(inflight, timeout=0.35, return_when=FIRST_COMPLETED)
            elif queue.pause_file.exists():
                return "paused"
            elif not any(queue.count(stage) for stage in capacity):
                if queue.count("done") != len(config["people"]):
                    return "attention"
                return "unpassed" if queue.count("fallback") else "complete"
            else:
                time.sleep(min(0.5, delay))
