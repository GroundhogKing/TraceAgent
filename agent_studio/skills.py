"""Local instruction-only skills. No script, URL or resource resolution."""

import hashlib
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

import yaml


@dataclass(frozen=True)
class Skill:
    name: str
    title: str
    description: str
    body: str
    digest: str
    source: str

    def matches_digest(self, digest):
        if self.digest == digest:
            return True
        # Older bundled files ended their header with this line. Only accept an exact match.
        legacy = self.source.replace("\n---\n", '\n  version: "1.0.0"\n---\n', 1)
        return hashlib.sha256(legacy.encode()).hexdigest() == digest


def parse(source):
    if len(source.encode()) > 32768 or "\0" in source:
        raise ValueError("技能文件应为不超过 32 KB 的文本。")
    match = re.fullmatch(r"---\n(.{1,4096}?)\n---\n(.+)", source, re.S)
    if not match or not match[2].strip():
        raise ValueError("请使用两行 --- 包围 YAML 元数据，并填写技能正文。")
    try:
        data = yaml.load(match[1], Loader=yaml.BaseLoader)
    except (yaml.YAMLError, RecursionError) as exc:
        raise ValueError("无法解析 YAML 元数据。") from exc
    meta = data.get("metadata", {}) if isinstance(data, dict) else None
    if not isinstance(meta, dict):
        raise ValueError("技能元数据应为键值对。")
    name = data.get("name")
    if (
        not isinstance(name, str)
        or not re.fullmatch(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*", name)
        or len(name) > 64
        or re.fullmatch(r"con|prn|aux|nul|(?:com|lpt)[1-9]", name)
    ):
        raise ValueError("name 请使用小写字母开头的英文标识，仅含小写字母、数字和连接号，最长 64 字符。")
    title = meta.get("display_name", name)
    desc = data.get("description")
    if not isinstance(title, str) or not re.fullmatch(r"[\w-]{1,64}", title):
        raise ValueError("显示名限 64 个汉字、字母、数字、下划线或连接号。")
    if not isinstance(desc, str) or not 1 <= len(desc.strip()) <= 300:
        raise ValueError("description 需填写 1–300 字的适用场景。")
    digest = hashlib.sha256(source.encode()).hexdigest()
    # Omit obsolete front matter in the editor without touching Markdown examples.
    if "version" in meta or "version" in data:
        meta.pop("version", None)
        data.pop("version", None)
        header = yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
        source = f"---\n{header}---\n{match[2]}"
    return Skill(
        name,
        title,
        " ".join(desc.split()),
        match[2].strip(),
        digest,
        source,
    )


def safe(path):
    if path.is_symlink() or getattr(path, "is_junction", lambda: False)() or path.resolve() != path:
        raise ValueError("技能目录不支持链接。")
    return path


class Library:
    def __init__(self, root):
        self.root = Path(root).resolve() / "skills"
        self.reload()

    def reload(self):
        self.items = {}
        self.errors = []
        try:
            if not safe(self.root).exists():
                return
            for folder in sorted(self.root.iterdir()):
                try:
                    path = safe(folder) / "SKILL.md"
                    if not safe(path).is_file():
                        continue
                    if path.stat().st_size > 32768 or path.stat().st_nlink != 1:
                        raise ValueError("文件过大或为硬链接。")
                    item = parse(path.read_text("utf-8-sig"))
                    if folder.name != item.name:
                        raise ValueError("目录与 name 不一致。")
                    self.check_title(item)
                    self.items[item.name] = item
                except (ValueError, OSError, RuntimeError) as exc:
                    self.errors.append(f"{folder.name} · {exc}")
        except (OSError, ValueError, RuntimeError) as exc:
            self.errors.append(str(exc))

    def check_title(self, item):
        for old in self.items.values():
            if old.name != item.name and {old.title, old.name} & {item.title, item.name}:
                raise ValueError("技能显示名或标识重复。")

    def write(self, source, old=None):
        item = parse(source)
        self.check_title(item)
        folder = safe(self.root) / item.name
        path = safe(folder) / "SKILL.md"
        if old:
            if old.name != item.name:
                raise ValueError("编辑时不可更改 name。")
            self.verify(old)
        elif safe(path).exists():
            raise ValueError("该标识已存在。")
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as f:
            tmp = Path(f.name)
            try:
                f.write(item.source.encode())
                f.close()
                tmp.replace(path)
            finally:
                f.close()
                tmp.unlink(missing_ok=True)
        self.reload()
        return self.items[item.name]

    def verify(self, old):
        self.reload()
        if self.items.get(old.name) != old:
            raise ValueError("文件已变更，请刷新后重试。")

    def remove(self, old):
        self.verify(old)
        folder = self.root / old.name
        (folder / "SKILL.md").unlink()
        if not any(folder.iterdir()):
            folder.rmdir()
        self.reload()
