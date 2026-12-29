"""Private, session-scoped artifacts. Only references minted here are passed to the UI."""

import hashlib
import json
import os
import re
import tempfile
import uuid
from pathlib import Path


def digest(data):
    return hashlib.sha256(data).hexdigest()


class SessionStore:
    def __init__(self, root, session_id, task_id, secrets=()):
        self.root = Path(root)
        self.session_id = session_id
        self.task_id = task_id
        self.secrets = [s for s in secrets if s]

    def directory(self, task):
        if not all(re.fullmatch("[0-9a-f]{32}", x) for x in (self.session_id, task)):
            raise ValueError("会话或任务标识无效。")
        path = self.root.resolve(strict=True)
        for name in (".traceagent", self.session_id, task):
            path = path / name
            if (
                path.is_symlink()
                or getattr(path, "is_junction", lambda: False)()
                or path.resolve() != path
            ):
                raise OSError("工作区内部路径异常")
        return path

    def clean(self, value):
        if isinstance(value, str):
            for secret in self.secrets:
                value = value.replace(secret, "[已隐藏]")
            return value
        if isinstance(value, dict):
            return {k: self.clean(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.clean(v) for v in value]
        return value

    def put(self, kind, value):
        folder = self.directory(self.task_id)
        folder.mkdir(parents=True, exist_ok=True)
        # Custom workspaces can themselves be repositories. Never replace an existing ignore file.
        try:
            with (folder.parent.parent / ".gitignore").open("x", encoding="ascii") as ignore:
                ignore.write("*\n")
        except FileExistsError:
            pass
        name = f"{kind}-{uuid.uuid4().hex}.json"
        payload = json.dumps(self.clean(value), ensure_ascii=False, indent=2).encode()
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as f:
            tmp = Path(f.name)
            try:
                f.write(payload)
                f.flush()
                os.fsync(f.fileno())
                f.close()
                tmp.replace(folder / name)
            finally:
                f.close()
                tmp.unlink(missing_ok=True)
        return {"task": self.task_id, "name": name, "digest": digest(payload), "size": len(payload)}

    def get(self, kind, ref):
        if not re.fullmatch(kind + r"-[0-9a-f]{32}\.json", ref["name"]):
            raise ValueError("工作区文件标识无效。")
        path = self.directory(ref["task"]) / ref["name"]
        if path.is_symlink() or path.resolve() != path:
            raise OSError("工作区文件路径异常")
        payload = path.read_bytes()
        if digest(payload) != ref["digest"]:
            raise ValueError("工作区文件已改变，无法继续使用。")
        return json.loads(payload)
