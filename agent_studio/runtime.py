import ast
import asyncio
import json
import math
import operator
import re
from datetime import datetime

import httpx

from .event_bus import EventType, as_bus
from .mcp_tools import ToolSessions
from .models import ChatModel
from .run_trace import RunTrace, usage_counts
from .state_machine import RunController
from .strategies import PLAN, REACT, REFLECTION, STRATEGIES

__all__ = ["PLAN", "REACT", "REFLECTION", "TOOLS", "Runtime", "calculate", "execute", "schema"]


def calculate(expr):
    ops = {
        ast.Add: operator.add,
        ast.Sub: operator.sub,
        ast.Mult: operator.mul,
        ast.Div: operator.truediv,
        ast.Mod: operator.mod,
    }
    if len(expr) > 160:
        raise ValueError("表达式过长")

    def walk(node):
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            v = node.value
        elif isinstance(node, ast.BinOp) and type(node.op) in ops:
            v = ops[type(node.op)](walk(node.left), walk(node.right))
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            v = walk(node.operand) * (-1 if isinstance(node.op, ast.USub) else 1)
        else:
            raise ValueError("仅支持数字、括号、加减乘除和取余")
        if not math.isfinite(v) or abs(v) > 10**100:
            raise ValueError("数值超出范围")
        return v

    return str(walk(ast.parse(expr.strip(), mode="eval").body))


TOOLS = {
    "calculator": ("计算器", "计算四则表达式，支持括号与取余", "expression", calculate),
    "clock": (
        "本地时间",
        "查询本机日期、时间与时区",
        "",
        lambda: datetime.now().astimezone().isoformat(timespec="seconds"),
    ),
    "text_stats": (
        "文本统计",
        "统计字符数、非空白字符数及行数",
        "text",
        lambda s: f"{len(s)} 个字符，{len(''.join(s.split()))} 个非空白字符，{len(s.splitlines())} 行",
    ),
}


def schema(name):
    _, desc, param, _ = TOOLS[name]
    props = {param: {"type": "string"}} if param else {}
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": desc,
            "parameters": {
                "type": "object",
                "properties": props,
                "required": list(props),
                "additionalProperties": False,
            },
        },
    }


def execute(name, args, allowed):
    if name not in allowed or name not in TOOLS:
        raise ValueError("未授权此工具")
    _, _, param, fn = TOOLS[name]
    if not isinstance(args, dict) or set(args) != ({param} if param else set()):
        raise ValueError("参数与工具定义不符")
    if param and (not isinstance(args[param], str) or len(args[param]) > 20000):
        raise ValueError("参数应为不超过 20000 字的文本")
    return fn(**args) if not param else fn(args[param])


class Runtime:
    def __init__(self, agent, cfg, enabled, emit, servers=(), controller=None, credentials=None):
        self.controller = controller or RunController()
        self.agent, self.cfg = agent, cfg
        self.bus = as_bus(emit)
        self.trace = RunTrace(self.bus)
        self.allowed = [n for n in agent["tools"] if n in enabled and n in TOOLS]
        self.remaining = agent["limit"]
        self.external = ToolSessions(
            servers, agent["tools"] if cfg["code"] != "offline" else [], credentials
        )
        self.definitions = [schema(n) for n in self.allowed] + self.external.schemas
        self.allowed.extend(self.external.names)

    async def step(self, label):
        await self.controller.checkpoint()
        if self.remaining <= 0:
            raise ValueError("已达到模型调用上限，可在智能体管理中提高上限。")
        self.remaining -= 1
        self.bus.publish(EventType.LOG, label)
        offline = self.cfg["code"] == "offline"
        self.trace.begin("offline" if offline else "model", label.splitlines()[0])

    async def ask(self, model, *args):
        try:
            msg = await model.ask(*args)
        except httpx.TimeoutException as exc:
            raise TimeoutError from exc
        finally:
            self.trace.active.update(usage_counts(model.usage))
        self.trace.end()
        return msg

    def finish_tool(self, result):
        self.trace.end("运行失败" if result.startswith("工具错误：") else "已完成")

    def tool(self, name, args):
        self.trace.begin("tool", TOOLS[name][0] if name in TOOLS else name)
        try:
            result = execute(name, json.loads(args), self.allowed)
        except (ValueError, ArithmeticError, SyntaxError, TypeError) as exc:
            result = "工具错误：" + str(exc)
        self.bus.publish(EventType.TOOL_COMPLETED, f"{name} · {args[:100]}\n{result[:180]}")
        self.finish_tool(result)
        return result

    async def loop(self, model, messages, final, *, phase=None, reserve=0, use_tools=True):
        while True:
            if self.remaining <= reserve:
                raise ValueError("模型调用上限不足以完成复核和修订，请提高上限。")
            await self.step(phase or ("生成回答" if final else "执行计划步骤"))
            msg = await self.ask(
                model, messages, self.definitions if use_tools else None, self.token if final else None
            )
            await self.controller.checkpoint()
            messages.append(msg)
            calls = msg.get("tool_calls")
            if not calls:
                if not (msg.get("content") or "").strip():
                    raise ValueError("模型未返回文本，请检查模型或工具支持。")
                return msg["content"]
            if not use_tools:
                raise ValueError("修订阶段不能调用工具。")
            if self.remaining <= reserve:
                raise ValueError("模型调用上限不足，未执行本轮工具。")
            if len(calls) > 12:
                raise ValueError("单轮请求工具过多。")
            if final:
                self.bus.publish(EventType.RESET)
            for call in calls:
                await self.controller.checkpoint()
                fn = call["function"]
                if fn["name"] in self.external.names:
                    self.trace.begin("tool", "MCP · " + self.external.label(fn["name"]))
                    result = await self.external.call(fn["name"], fn["arguments"])
                    self.finish_tool(result)
                    self.bus.publish(
                        EventType.TOOL_COMPLETED,
                        f"MCP · {self.external.label(fn['name'])}\n{result[:180]}",
                    )
                else:
                    result = self.tool(fn["name"], fn["arguments"])
                messages.append({"role": "tool", "tool_call_id": call["id"], "content": result})

    def token(self, text):
        self.bus.publish(EventType.TOKEN, text)

    async def run(self, history, query):
        return await self.controller.run(
            lambda: self._execute(history, query), self.bus, trace=self.trace
        )

    async def _execute(self, history, query):
        strategy = STRATEGIES.get(self.agent["strategy"])
        if not strategy:
            raise ValueError("未知执行策略，请重新选择。")
        self.bus.publish(EventType.LOG, self.agent["strategy"] + " · " + self.cfg["model"])
        if self.cfg["code"] == "offline":
            return await self.offline(history, query, strategy.name)
        messages = [
            {"role": "system", "content": self.agent["prompt"]},
            *history,
            {"role": "user", "content": query},
        ]
        async with httpx.AsyncClient(timeout=60) as client, self.external:
            return await strategy.execute(
                self, ChatModel(self.cfg, client, self.controller.checkpoint), messages
            )

    async def offline(self, history, query, strategy):
        """Simulate decisions only. Tools still use the normal authorization and execution path."""
        plan = strategy == PLAN
        tasks = []
        if "时间" in query or "日期" in query:
            tasks.append(("clock", {}))
        if "统计" in query:
            tasks.append(("text_stats", {"text": re.split("[:：]", query, 1)[-1]}))
        elif match := re.search(r"[\d(+-][\d\s.()+*/%×÷-]*", query):
            tasks.append(("calculator", {"expression": match[0].replace("×", "*").replace("÷", "/")}))
        if plan:
            await self.step("制定计划\n" + " → ".join([TOOLS[k][0] for k, _ in tasks] + ["汇总"]))
            await asyncio.sleep(0.15)
        results = []
        for k, args in tasks:
            title = TOOLS[k][0]
            await self.step(("执行步骤" if plan else "选择工具") + " · " + title)
            await asyncio.sleep(0.15)
            await self.controller.checkpoint()
            results.append(title + "：" + self.tool(k, json.dumps(args, ensure_ascii=False)))
        if strategy == REFLECTION:
            await self.step("生成初稿")
            await self.step("复核初稿 · 本地规则")
            if any("工具错误：" in item for item in results):
                results.append("部分工具执行失败，请检查工具授权和输入。")
            await self.step("修订回答")
        else:
            await self.step("汇总结果" if plan else "生成回答")
        answer = "\n".join(results)
        if not answer:
            answer = (
                "上一轮问题：" + history[-2]["content"]
                if history and "上一" in query
                else "离线测试支持四则运算、查询时间、文本统计和回顾上一轮问题。自由问答需要在模型管理中启用真实模型。"
            )
        if self.cfg["stream"]:
            for char in answer:
                await self.controller.checkpoint()
                self.token(char)
                await asyncio.sleep(0.016)
        else:
            self.token(answer)
        return answer
