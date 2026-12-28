"""OpenAI-compatible Chat Completions profiles, matching TraceRAG's presets."""

import json
import os
from urllib.parse import urlsplit

from dotenv import dotenv_values

PRESETS = {
    "openai": ("OpenAI", "https://api.openai.com/v1", "gpt-5.4-mini"),
    "deepseek": ("DeepSeek", "https://api.deepseek.com", "deepseek-flash"),
    "dashscope": ("通义千问", "https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen-plus"),
    "anthropic": ("Claude", "https://api.anthropic.com/v1", "claude-sonnet-4-6"),
    "gemini": ("Gemini", "https://generativelanguage.googleapis.com/v1beta/openai", "gemini-4-hydrogen"),
    "ollama": ("Ollama", "http://127.0.0.1:11434/v1", "qwen3:8b"),
    "custom": ("自定义", "", ""),
    "offline": ("离线测试", "", "本地规则模拟器"),
}


def profiles(path, saved):
    env = dotenv_values(path, interpolate=False)
    result = {}
    for code, (_, url, model) in PRESETS.items():
        if code == "offline":
            result[code] = {
                "code": code,
                "model": model,
                "url": "",
                "key": "",
                "stream": saved.get(code, {}).get("stream", True),
            }
            continue

        def read(name, default="", code=code):
            k = code.upper() + "_" + name
            if env.get(code.upper() + "_API_KEY"):
                return env.get(k) or default
            return os.getenv(k) or env.get(k) or default

        base = read("BASE_URL", url).strip().rstrip("/")
        cfg = {"code": code, "model": read("MODEL", model), "url": base, "stream": True}
        cfg.update(saved.get(code, {}))
        cfg["key"] = read("API_KEY").strip() if cfg["url"] == base else ""
        result[code] = cfg
    return result


def validate(cfg):
    if cfg["code"] == "offline":
        return
    if cfg["code"] not in PRESETS:
        raise ValueError("请选择模型服务商。")
    url = cfg["url"]
    p = urlsplit(url)
    local = p.hostname in ("127.0.0.1", "localhost", "::1")
    if (
        not p.hostname
        or p.port == 0
        or p.query
        or p.fragment
        or any(c.isspace() or c in "{}\\@" for c in url)
        or url.endswith("/chat/completions")
    ):
        raise ValueError("请填写完整的接口根地址，省略 /chat/completions。")
    if p.scheme != "https" and not (local and p.scheme == "http"):
        raise ValueError("远程地址必须使用 HTTPS，仅本机可使用 HTTP。")
    if not cfg["model"]:
        raise ValueError("请填写模型 ID。")
    if not cfg["key"] and not (local and cfg["code"] in ("ollama", "custom")):
        raise ValueError("请在模型管理中填写此地址的 API Key 并保存。")


class ChatModel:
    def __init__(self, cfg, client, checkpoint=None):
        self.checkpoint = checkpoint
        self.usage = None
        self.include_usage = True
        validate(cfg)
        self.cfg, self.client = cfg, client

    async def ask(self, messages, tools=None, token=None):
        self.usage = None
        cfg = self.cfg
        stream = bool(token and cfg["stream"])
        body = {"model": cfg["model"], "messages": messages, "stream": stream}
        if tools:
            body["tools"] = tools
        headers = {"Authorization": "Bearer " + cfg["key"]} if cfg["key"] else {}
        if stream and self.include_usage:
            body["stream_options"] = {"include_usage": True}
        while True:
            async with self.client.stream(
                "POST", cfg["url"] + "/chat/completions", headers=headers, json=body
            ) as res:
                if res.status_code in (400, 422) and "stream_options" in body:
                    detail = (await res.aread()).lower()
                    if b"stream_options" in detail or b"include_usage" in detail:
                        # Retry only an explicit option rejection, once per model instance.
                        self.include_usage = False
                        body.pop("stream_options")
                        if self.checkpoint:
                            await self.checkpoint()
                        continue
                return await self._parse(res, token)

    async def _parse(self, res, token):
        if not res.is_success:
            raise ValueError(f"HTTP {res.status_code} · 请检查地址、密钥、模型及工具调用支持。")
        if "text/event-stream" not in res.headers.get("content-type", ""):
            data = json.loads(await res.aread())
            self.usage = data.get("usage")
            if self.checkpoint:
                await self.checkpoint()
            msg = data["choices"][0]["message"]
            if token and msg.get("content"):
                token(msg["content"])
            return msg
        parts, calls = [], {}
        ended = False
        async for line in res.aiter_lines():
            if self.checkpoint:
                await self.checkpoint()
            if not line.startswith("data:"):
                continue
            raw = line[5:].strip()
            if raw == "[DONE]":
                ended = True
                break
            obj = json.loads(raw)
            if obj.get("usage"):
                self.usage = obj["usage"]
            if "error" in obj:
                raise ValueError("模型流返回错误，请检查模型配置。")
            if not obj.get("choices"):
                continue
            choice = obj["choices"][0]
            ended |= bool(choice.get("finish_reason"))
            delta = choice.get("delta", {})
            if chunk := delta.get("content"):
                parts.append(chunk)
                if token:
                    token(chunk)
            for item in delta.get("tool_calls") or []:
                call = calls.setdefault(
                    item["index"],
                    {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                )
                call["id"] += item.get("id") or ""
                for k in ("name", "arguments"):
                    call["function"][k] += (item.get("function") or {}).get(k) or ""
        if not ended:
            raise ValueError("流式响应中断，请重试。")
        msg = {"role": "assistant", "content": "".join(parts) or None}
        if calls:
            msg["tool_calls"] = list(calls.values())
        return msg
