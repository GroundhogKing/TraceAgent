"""Files scoped to one skill. Index names only, read individual files on demand."""

import hashlib
import os
import re
import stat
import tempfile
from pathlib import Path

from .skills import safe

GROUPS = {"references": "参考资料", "assets": "模板与素材"}
TEXT = {".md", ".txt", ".json", ".csv"}
BINARY = {".png", ".jpg", ".jpeg", ".pdf", ".docx", ".xlsx", ".pptx"}
TEXT_LIMIT = 64 * 1024
BINARY_LIMIT = 16 * 1024 * 1024


def is_text(path):
    return Path(path).suffix.lower() in TEXT


def decode(data):
    if len(data) > TEXT_LIMIT or b"\0" in data:
        raise ValueError("文本资源须为 64 KB 以内的 UTF-8 文本。")
    try:
        return data.decode("utf-8-sig")
    except UnicodeError as exc:
        raise ValueError("请使用 UTF-8 编码。") from exc


def digest(data):
    return hashlib.sha256(data).hexdigest()


def validate_part(part):
    if (
        not re.fullmatch(r"[\w-][\w. -]{0,95}", part)
        or part.endswith((".", " "))
        or re.fullmatch(r"con|prn|aux|nul|(?:com|lpt)[1-9¹²³]", part.split(".")[0].rstrip(), re.I)
    ):
        raise ValueError("文件名仅支持文字、数字、空格、点、下划线和短横线。")


def limit(path):
    if is_text(path):
        return TEXT_LIMIT
    if path.startswith("assets/") and Path(path).suffix.lower() in BINARY:
        return BINARY_LIMIT
    raise ValueError("不支持该资源类型。")


def check_file(file, maximum):
    info = file.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("仅支持普通文件。")
    if info.st_size > maximum:
        raise ValueError(f"文件超过 {maximum // 1024} KB。")
    return info.st_size


def read_file(file, maximum):
    check_file(safe(file), maximum)
    with file.open("rb") as f:
        data = f.read(maximum + 1)
    if len(data) > maximum:
        raise ValueError("文件过大。")
    return data


class Resources:
    def __init__(self, root, name):
        validate_part(name)
        self.root = root
        self.name = name

    def folder(self):
        return safe(safe(self.root) / self.name)

    def resolve(self, path):
        parts = path.split("/")
        if not 2 <= len(parts) <= 6 or parts[0] not in GROUPS or len(path) > 200:
            raise ValueError("资源路径无效。")
        file = self.folder()
        for part in parts:
            validate_part(part)
            file = safe(file / part)
        limit(path)
        return file

    def index(self):
        files = {}
        errors = []

        def scan(folder, prefix, depth):
            for child in sorted(folder.iterdir()):
                key = prefix + "/" + child.name
                try:
                    validate_part(child.name)
                    safe(child)
                    if child.is_dir():
                        if depth >= 5:
                            raise ValueError("目录层级过深。")
                        scan(child, key, depth + 1)
                    else:
                        file = self.resolve(key)
                        files[key] = check_file(file, limit(key))
                except (OSError, RuntimeError, ValueError):
                    errors.append(key)

        for group in GROUPS:
            try:
                folder = safe(self.folder() / group)
                if folder.exists():
                    scan(folder, group, 1)
            except (OSError, RuntimeError, ValueError):
                errors.append(group)
        return files, errors

    def read(self, path):
        return read_file(self.resolve(path), limit(path))

    def save(self, path, data, previous=None):
        file = self.resolve(path)
        if len(data) > limit(path):
            raise ValueError("文本上限为 64 KB，二进制素材上限为 16 MB。")
        if is_text(path):
            decode(data)
        if not safe(self.folder() / "SKILL.md").is_file():
            raise ValueError("技能不存在，请刷新。")
        if previous is None and file.exists():
            raise ValueError("同名资源已存在。")
        file.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=file.parent, delete=False) as f:
            temp = Path(f.name)
            try:
                f.write(data)
                f.close()
                self.resolve(path)
                if previous is None:
                    # A concurrent create must never overwrite an existing file.
                    if os.name == "nt":
                        temp.rename(file)
                    else:
                        os.link(temp, file)
                else:
                    self.verify(path, previous)
                    temp.replace(file)
            finally:
                f.close()
                temp.unlink(missing_ok=True)

    def verify(self, path, previous):
        if digest(self.read(path)) != previous:
            raise ValueError("资源已变化，请刷新后重试。")

    def remove(self, path, previous):
        self.verify(path, previous)
        self.resolve(path).unlink()
