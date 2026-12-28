"""MCP secrets stay outside workspace state. Only explicitly managed .env lines are writable."""

import io
import os
import re
import tempfile
import uuid
from pathlib import Path

from dotenv.parser import parse_stream

TYPES = {"bearer": "Bearer Token", "api_key": "API Key"}
RESERVED = {
    "host",
    "authorization",
    "proxy-authorization",
    "connection",
    "cookie",
    "set-cookie",
    "transfer-encoding",
    "upgrade",
    "origin",
    "referer",
    "accept",
    "accept-encoding",
    "expect",
    "te",
    "trailer",
    "user-agent",
    "last-event-id",
    "forwarded",
    "via",
}


def valid_secret(value):
    return bool(re.fullmatch(r"[!-~]+", value))


def managed_line(item, secret):
    escaped = secret.replace("\\", "\\\\").replace("'", "\\'")
    return f"{item['env_key']}='{escaped}'  # TraceAgent:{item['id']}"


def atomic_write(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".env.", delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
            f.close()
            tmp.replace(path)
        finally:
            f.close()
            tmp.unlink(missing_ok=True)


class CredentialManager:
    def __init__(self, root, state, save):
        self.path = Path(root) / ".env"
        self.state = state
        self.save = save
        self.items = state.setdefault("credentials", {})
        self.secrets = {}
        if any(c["env_key"] for c in self.items.values()):
            try:
                _, rows = self._read()
            except (OSError, ValueError):
                return
            for key, item in self.items.items():
                if item["env_key"]:
                    matches = [r for r in rows if r.key == item["env_key"]]
                    if len(matches) == 1 and self._owned(matches[0], item):
                        self.secrets[key] = matches[0].value

    def _read(self):
        raw = self.path.read_bytes() if self.path.exists() else b""
        rows = list(parse_stream(io.StringIO(raw.decode("utf-8-sig"))))
        return raw, rows

    @staticmethod
    def _owned(row, item):
        return valid_secret(row.value or "") and row.original.string.strip() == managed_line(
            item, row.value
        )

    def _rewrite(self, old, new, secret):
        raw, rows = self._read()
        original = raw.decode("utf8")
        text = original
        if any(r.error for r in rows):
            raise ValueError(".env 格式异常，未写入。")
        if old and old["env_key"]:
            matches = [r for r in rows if r.key == old["env_key"]]
            if matches:
                if (
                    len(matches) != 1
                    or not self._owned(matches[0], old)
                    or matches[0].value != self.secrets.get(old["id"])
                ):
                    raise ValueError(".env 条目已变更或重复，请检查后重启。")
                line = managed_line(old, matches[0].value)
                prefix, _, suffix = text.rpartition(line)
                text = prefix + (suffix[2:] if suffix.startswith("\r\n") else suffix.removeprefix("\n"))
        if new and new["env_key"]:
            var = new["env_key"]
            if (
                var in os.environ
                or any(r.key == var and (not old or var != old["env_key"]) for r in rows)
                or any(c["env_key"] == var and c["id"] != new["id"] for c in self.items.values())
            ):
                raise ValueError("变量名已占用，请换一个 MCP_ 开头的名称。")
            nl = "\r\n" if "\r\n" in original else "\n"
            if text and not text.endswith("\n"):
                text += nl
            text += managed_line(new, secret) + nl
        if text != original:
            exists = self.path.exists()
            atomic_write(self.path, text.encode("utf8"))
            return lambda: atomic_write(self.path, raw) if exists else self.path.unlink()
        return None

    def linked(self, key):
        return [s for s in self.state["mcp_servers"] if s.get("credential_id") == key]

    def put(self, key, name, kind, header, secret, env_key=""):
        key = key or uuid.uuid4().hex
        old = self.items.get(key)
        name = name.strip()
        if not name or any(
            i != key and c["name"].casefold() == name.casefold() for i, c in self.items.items()
        ):
            raise ValueError("请填写不重复的认证名称。")
        if kind not in TYPES:
            raise ValueError("不支持的认证类型。")
        if kind == "bearer":
            header = "Authorization"
        elif (
            not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", header)
            or header.lower() in RESERVED
            or header.lower().startswith(("content-", "mcp-", "proxy-", "x-forwarded-", "sec-"))
        ):
            raise ValueError("请使用独立的认证请求头，例如 X-API-Key。")
        if env_key and not re.fullmatch(r"MCP_[A-Z0-9_]{1,60}", env_key):
            raise ValueError("变量名需以 MCP_ 开头，仅使用大写字母、数字和下划线。")
        secret = secret or self.secrets.get(key, "")
        if not valid_secret(secret):
            raise ValueError("请填写不含空格、换行的有效凭据，无需 Bearer 前缀。")
        item = {"id": key, "name": name, "type": kind, "header": header, "env_key": env_key}
        self._commit(key, old, item, secret)
        return key

    def remove(self, key):
        self._commit(key, self.items[key], None, "")

    def _commit(self, key, old, new, secret):
        undo = None
        if (old and old["env_key"]) or (new and new["env_key"]):
            undo = self._rewrite(old, new, secret)
        if new:
            self.items[key] = new
        else:
            del self.items[key]
        try:
            if not self.save():
                raise ValueError("认证配置未保存。")
        except Exception:
            if old:
                self.items[key] = old
            else:
                self.items.pop(key, None)
            if undo:
                undo()
            raise
        if new:
            self.secrets[key] = secret
        else:
            self.secrets.pop(key, None)

    def redact(self, server, text):
        secret = self.secrets.get(server.get("credential_id"))
        return text.replace(secret, "[已隐藏]") if secret else text

    def headers(self, server):
        key = server.get("credential_id")
        if not key:
            return {}
        if server["transport"] != "http" or server.get("credential_target") != server["target"]:
            raise ValueError("MCP 地址变更，请重新选择认证并发现工具。")
        item = self.items.get(key)
        if not item or key not in self.secrets:
            raise ValueError("MCP 认证缺失，请在工具中心补充凭据或重新绑定。")
        value = self.secrets[key]
        return {item["header"]: "Bearer " + value if item["type"] == "bearer" else value}
