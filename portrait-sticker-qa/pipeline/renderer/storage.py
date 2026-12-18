import hashlib
import json
import logging
import os
from contextlib import contextmanager
from datetime import datetime, timezone

from PIL import Image


def group_order(path):
    """Interleave the ten 100-person annotation groups while retaining stable IDs."""
    index = int(path.stem[1:]) - 1
    return index % 100, index // 100


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def fingerprint(value):
    body = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(body.encode()).hexdigest()


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def checkpoint(path):
    if path.is_file():
        try:
            value = read(path)
            if not isinstance(value, dict):
                raise ValueError("Expected a JSON object")
            return value
        except (ValueError, UnicodeError) as error:
            logging.warning("Invalid checkpoint %s will be rebuilt: %s", path, error)
    return {}


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    tmp.replace(path)


def valid(path, digest):
    return bool(digest and path.is_file() and sha(path) == digest)


def png(path, size=None, mode=None):
    with Image.open(path) as im:
        if im.format != "PNG" or (size and im.size != size) or (mode and im.mode != mode):
            raise ValueError(f"Invalid PNG {path}: {im.format} {im.size} {im.mode}")
        im.verify()
    with Image.open(path) as im:
        im.load()
    return sha(path)


@contextmanager
def lock(path):
    """The OS releases this lock even after a worker is forcibly terminated."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as stream:
        stream.seek(0, 2)
        if stream.tell() == 0:
            stream.write(b"0")
            stream.flush()
        stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (PermissionError, BlockingIOError) as error:
            raise WorkerBusy from error
        yield


class WorkerBusy(Exception):
    pass
