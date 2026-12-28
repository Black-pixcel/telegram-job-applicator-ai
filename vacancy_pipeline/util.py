"""Private atomic files and deterministic serialization."""

import hashlib
import json
import os
import time
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone


def utcnow():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def read_json(value):
    def reject(token):
        raise ValueError(f"Недопустимое число JSON: {token}")

    def unique_keys(pairs):
        obj = {}
        for key, item in pairs:
            if key in obj:
                raise ValueError(f"Повторяющееся поле JSON: {key}")
            obj[key] = item
        return obj

    return json.loads(value, parse_constant=reject, object_pairs_hook=unique_keys)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


@contextmanager
def atomic_text(path, *, encoding="utf-8", newline=None):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline=newline) as stream:
            yield stream
            stream.flush()
            os.fsync(stream.fileno())
        replace_file(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def write_text(path, text):
    with atomic_text(path) as stream:
        stream.write(text)


def write_json(path, value):
    write_text(path, json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n")


def replace_file(source, destination):
    for delay in (0.04, 0.12, None):
        try:
            os.replace(source, destination)
            return
        except PermissionError:
            if delay is None:
                raise
            time.sleep(delay)
