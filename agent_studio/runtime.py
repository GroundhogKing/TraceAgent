import ast
import asyncio
import copy
import json
import math
import operator
import re
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

import httpx

from . import code_executor as sandbox
from . import sandbox_files
from . import workspace_files as wf
from .context import READ_SCHEMA, READER, Context, dump, tokens
from .event_bus import EventType, as_bus
from .mcp_tools import ToolSessions
from .memory import ERRORS as MEMORY_ERRORS
from .memory_search import SEARCH, SEARCH_SCHEMA, Retriever, session_digest
from .models import ChatModel
from .run_trace import RunTrace, usage_counts
from .skill_access import LIST, READ
from .skill_runtime import LOAD, TaskSkills
from .skills import Library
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


class BudgetStop(Exception):
    pass


class Runtime:
    def __init__(
        self,
        agent,
        cfg,
        enabled,
        emit,
        servers=(),
        controller=None,
        credentials=None,
        *,
        execution=None,
        approve=None,
    ):
        self.controller = controller or RunController()
        self.agent, self.cfg = agent, cfg
        self.bus = as_bus(emit)
        self.trace = RunTrace(self.bus)
        self.allowed = [n for n in agent["tools"] if n in enabled and n in TOOLS]
        self.skills = TaskSkills(self, {})
        self.remaining = agent["limit"]
        self.external = ToolSessions(
            servers, agent["tools"] if cfg["code"] != "offline" else [], credentials
        )
        self.definitions = [schema(n) for n in self.allowed] + self.external.schemas
        self.policy = sandbox.Policy.load(execution)
        self.approve = approve
        self.attempts = 0
        self.python_enabled = (
            cfg["code"] != "offline" and sandbox.NAME in enabled and sandbox.NAME in agent["tools"]
        )
        if self.python_enabled:
            self.allowed.append(sandbox.NAME)
        self.allowed.extend(self.external.names)
        self.file_grants = (
            set(enabled).intersection(agent["tools"], wf.LABELS) if cfg["code"] != "offline" else set()
        )
        self.files = None
        self.python_schema = sandbox.SCHEMA

    async def step(self, label):
        await self.controller.checkpoint()
        if self.remaining <= 0:
            raise ValueError("已达到模型调用上限，可在智能体管理中提高上限。")
        self.remaining -= 1
        if self.cfg["code"] != "offline":
            self.label = label
            return
        self.bus.publish(EventType.LOG, label)
        self.trace.begin("offline", label.splitlines()[0])

    async def request_summary(self, messages):
        self.remaining -= 1
        try:
            return await self.request(self.model, "结构化摘要", messages, None, None, True)
        except httpx.HTTPError as exc:
            raise ValueError("摘要请求失败") from exc

    async def request(self, model, label, messages, tools, token, summary=False):
        await self.controller.checkpoint()
        self.bus.publish(EventType.LOG, label)
        self.trace.begin("model", label.splitlines()[0])
        try:
            msg = await model.ask(messages, tools, token)
        except Exception:
            self.trace.active.update(usage_counts(model.usage))
            if summary:
                self.trace.end("运行失败")
            raise
        counts = usage_counts(model.usage)
        self.trace.active.update(counts)
        self.ctx.spent += counts.get("total", counts.get("input", 0) + counts.get("output", 0))
        self.ctx.stats["spent"] = self.ctx.spent
        self.trace.end()
        if not summary:
            self.ctx.records.append(
                {
                    "stage": label,
                    "content": msg.get("content") or "",
                    "proposed": [c["function"]["name"] for c in msg.get("tool_calls") or []],
                }
            )
        if self.ctx.spent * 10 >= self.ctx.task_limit * 9:
            try:
                await self.ctx.checkpoint()
            except ValueError as exc:
                raise BudgetStop(str(exc)) from exc
            raise BudgetStop
        return msg

    async def ask(self, model, messages, tools=None, token=None, *, reserve=2, planning=False, keep=0):
        if (
            tools is not None
            and self.python_enabled
            and self.attempts < sandbox.LIMIT
            and self.remaining > keep
        ):
            tools = [*tools, self.python_schema]
            if wf.RUN in self.allowed:
                tools.append(wf.schema(wf.RUN, True, wf.EXPORT in self.file_grants))
        if tools is not None and self.files and self.files.count < 32 and self.remaining > keep:
            tools = [*tools, *(wf.schema(n) for n in wf.TOOLS if n != wf.RUN and n in self.allowed)]
        if tools is not None and self.memory and self.searches < 3 and self.remaining > 0:
            tools = [*tools, SEARCH_SCHEMA]
        mode = "plan" if planning else ""
        if tools is not None and self.skills.pending and self.remaining > keep:
            if tools or self.ctx.refs:
                tools = [*tools, self.skills.schema()]
                mode = "tool"
            elif not self.skills.loaded:
                mode = "text"
        resources = self.skills.resources
        if tools is not None and resources.paths and self.remaining > keep:
            if tools or self.ctx.refs:
                tools = [*tools, *resources.schemas()]
            elif resources.text_offer():
                mode = "resources"
        if tools is not None and self.ctx.refs:
            tools = [*tools, READ_SCHEMA]
        assembled = await self.ctx.build(messages, tools, reserve, skill_mode=mode)
        try:
            reply = await self.request(model, self.label, assembled, tools, token)
            reply.pop("skill_choice", None)
            reply.pop("resource_choice", None)
            if mode == "resources" and not reply.get("tool_calls"):
                content = (reply.get("content") or "").strip()
                if content.startswith("@resources "):
                    reply = {"resource_choice": resources.parse_choice(content)}
            if mode == "text" and not reply.get("tool_calls"):
                chosen = self.skills.text_choice(reply.get("content") or "")
                if chosen:
                    reply = {"skill_choice": chosen}
            self.ctx.used_memory_ids.update(self.ctx.selected_memory_ids)
            self.ctx.searched_memory_ids.update(self.ctx.selected_search_ids)
            return reply
        except httpx.TimeoutException as exc:
            raise TimeoutError from exc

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

    async def search_memory(self, call):
        self.trace.begin("tool", "搜索全局记忆")
        result = await self._search_memory(call)
        self.finish_tool(result)
        return result

    async def _search_memory(self, call):
        if not self.memory or self.searches >= 3:
            return "工具错误：未启用记忆读取或已达到本轮检索上限。"
        self.searches += 1
        self.ctx.stats["memory_searches"] = self.searches
        try:
            args = json.loads(call["function"]["arguments"])
            if not isinstance(args, dict) or set(args) != {"query"}:
                raise ValueError
            query = args["query"]
            if not isinstance(query, str) or not query.strip() or len(query) > 512:
                raise ValueError
        except (ValueError, TypeError, KeyError):
            return "工具错误：请提供 1 至 512 字的 query。"
        try:
            items = await asyncio.to_thread(self.memory.entries, active=True)
        except MEMORY_ERRORS:
            self.ctx.stats["memory_error"] = True
            return "工具错误：无法读取全局记忆。"
        retriever = Retriever(self.memory, None, self.controller.checkpoint, self.ctx.stats)
        hits = await retriever.search(items, query.strip())
        if not hits:
            return "未找到相关记忆。"
        # Providers may reuse a tool call ID across successive model responses.
        placeholder = f"第 {self.searches} 次记忆检索已完成，结果仅供本轮参考。"
        self.ctx.memory_results[placeholder] = [(x["content"], x["id"]) for x in hits]
        return placeholder

    async def file_tool(self, name, raw):
        self.trace.begin("tool", wf.TOOLS[name][0])
        try:
            if not self.files or name not in self.allowed or self.files.count >= 32:
                raise ValueError("工作区工具未授权或已达本轮 32 次上限。")
            self.files.count += 1
            payload, item = await asyncio.to_thread(self.files.call, name, raw)
            if item:
                self.bus.publish(EventType.ARTIFACT, dump(item))
            result = dump(self.ctx.store.clean(payload))
        except (OSError, TypeError, UnicodeError, RecursionError, json.JSONDecodeError):
            result = "工具错误：请检查工作区权限、相对路径、参数和文本编码。"
        except ValueError as exc:
            result = "工具错误：" + str(exc)
        self.finish_tool(result)
        return result

    async def execute_python(self, raw, name=sandbox.NAME):
        self.trace.begin("tool", "Python 沙箱" if name == sandbox.NAME else "运行 Python 文件")
        try:
            result = await self._run_python(raw,name)
        except (OSError, TypeError, UnicodeError, RecursionError, json.JSONDecodeError):
            result = "工具错误：请检查脚本、文件路径和 UTF-8 编码。"
        except ValueError as exc:
            result = "工具错误：" + str(exc)
        await self.controller.checkpoint()
        self.finish_tool(result)
        return result

    async def _run_python(self, raw, name=sandbox.NAME):
        if not self.python_enabled or self.attempts >= sandbox.LIMIT:
            raise ValueError("未授权或已达到本轮 Python 执行上限，停止调用。")
        self.attempts += 1
        if name not in self.allowed:
            raise ValueError("运行工作区脚本需要读取文件和 Python 沙箱授权。")
        transfer = False
        if self.files:
            script, code, inputs, outputs = await asyncio.to_thread(self.files.prepare, name, raw)
            transfer = name == wf.RUN or bool(inputs or outputs)
            if name == sandbox.NAME:
                sandbox.parse_code(dump({"code": code}))
        else:
            code = sandbox.parse_code(raw)
        preview = code
        if transfer:
            preview = (
                f"# 脚本 {script} · 输入 {', '.join(inputs) or '无'} · 暂存 {', '.join(outputs) or '无'}\n"
                + code
            )
        if not self.policy.automatic and (not self.approve or not await self.approve(preview)):
            self.python_enabled = False
            raise ValueError("用户未批准运行，本轮停止调用 Python。")
        await self.controller.checkpoint()
        try:
            if transfer:
                source = await asyncio.to_thread(sandbox_files.encode, script, code, inputs, outputs)
                await self.controller.checkpoint()
                report = await sandbox.run_container(source, self.policy, output_limit=12 * 1024 * 1024)
            else:
                report = await sandbox.run_container(code, self.policy)
        except TimeoutError:
            return "工具错误：Python 沙箱执行超时，请缩短运行时间后重试。"
        except OverflowError:
            return "工具错误：输出超过 32 KiB，请精简输出后重试。"
        except (OSError, ValueError) as exc:
            self.python_enabled = False
            reason = str(exc) if isinstance(exc, ValueError) else "无法启动 Docker，请检查本地安装。"
            return "工具错误：" + reason + " 本轮停止调用 Python。"
        if transfer:
            report, files = await asyncio.to_thread(sandbox_files.decode, report, outputs)
            if sum(map(len, (*self.files.staged.values(), *files.values()))) > wf.MAX_TRANSFER:
                raise ValueError("暂存产物超过 8 MiB，请先导出已有产物。")
            self.files.staged.update(files)
        if self.ctx.store:
            report = self.ctx.store.clean(report)
        if not report["success"]:
            return "工具错误：请根据报错修正完整脚本并重新验证。" + dump(report)
        return dump(report)

    async def execute_tools(self, messages, final):
        calls = messages[-1]["tool_calls"]
        if len(calls) > 12:
            raise ValueError("单轮请求工具过多。")
        if final:
            self.bus.publish(EventType.RESET)
        self.ctx.stats["pending"] = tokens([messages[-1]])
        for call in calls:
            await self.controller.checkpoint()
            fn = call["function"]
            if fn["name"] in (sandbox.NAME, wf.RUN):
                result = await self.execute_python(fn.get("arguments"), fn["name"])
            elif fn["name"] in wf.TOOLS:
                result = await self.file_tool(fn["name"], fn.get("arguments"))
            elif fn["name"] in (LIST, READ):
                result = await self.skills.resources.call(fn["name"], fn.get("arguments"))
            elif fn["name"] == LOAD:
                result = await self.skills.call(fn.get("arguments"))
            elif fn["name"] == SEARCH:
                # Only retain a placeholder in the graph and checkpoints. Context fits the
                # actual hits to each request, without logging memory text or arguments.
                result = await self.search_memory(call)
            elif fn["name"] == READER and self.ctx.refs:
                self.trace.begin("tool", "读取工具结果")
                result = await self.ctx.read(fn["arguments"])
                self.finish_tool(result)
            elif fn["name"] in self.external.names:
                self.trace.begin("tool", "MCP · " + self.external.label(fn["name"]))
                result = await self.call_external(fn["name"], fn["arguments"])
                self.finish_tool(result)
                self.bus.publish(
                    EventType.TOOL_COMPLETED,
                    f"MCP · {self.external.label(fn['name'])}\n{result[:180]}",
                )
            else:
                result = self.tool(fn["name"], fn["arguments"])
            if fn["name"] not in (READER, LIST, READ):
                result = await self.ctx.offload(fn["name"], result)
            if fn["name"] not in (SEARCH, LOAD, LIST, READ, sandbox.NAME) and fn["name"] not in wf.TOOLS:
                self.ctx.records.append({"tool": fn["name"], "result": result[:1500]})
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": result})
            self.ctx.stats["pending"] += tokens([messages[-1]])
            self.trace.publish()

    def token(self, text):
        self.bus.publish(EventType.TOKEN, text)

    async def run(
        self,
        history,
        query,
        *,
        store=None,
        summary=None,
        resume=None,
        interrupted=(),
        memory=None,
        memory_index=None,
        skill_root=None,
    ):
        self.skill_root = skill_root
        if self.file_grants and store:
            self.files = wf.Files(store.root, self.file_grants)
            self.allowed.extend(
                n
                for n, (_, required, _, _) in wf.TOOLS.items()
                if required <= self.file_grants
                and (n not in (wf.RUN, "export_artifacts") or self.python_enabled)
            )
            self.python_schema = copy.deepcopy(sandbox.SCHEMA)
            wf.extend(
                self.python_schema["function"]["parameters"]["properties"],
                wf.READ in self.file_grants,
                wf.EXPORT in self.file_grants,
            )
        self.skills = TaskSkills(self, {})
        self.ctx = Context(self, store, history, query, interrupted)
        self.memory = memory if self.cfg["code"] != "offline" and self.agent.get("memory_read") else None
        self.memory_index = memory_index
        self.searches = 0
        self.summary_ref, self.resume_ref = summary, resume
        self.external.keep_full = store is not None
        turn = {"query": query}
        try:
            turn["answer"] = await self.controller.run(
                lambda: self._execute(history, query), self.bus, trace=self.trace
            )
            if self.ctx.used_memory_ids:
                try:
                    self.memory.record_access(
                        self.ctx.used_memory_ids, searched=self.ctx.searched_memory_ids
                    )
                except MEMORY_ERRORS:
                    self.ctx.stats["memory_error"] = True
            return turn["answer"]
        except Exception as exc:
            turn["error"] = str(exc)
            raise
        finally:
            if self.files:
                self.files.staged.clear()
            if self.trace.context is not None:
                turn["status"] = self.controller.state.value
                self.ctx.retained(history, turn)
                self.trace.publish()

    @asynccontextmanager
    async def tool_session(self):
        # Graph nodes run in different tasks. AnyIO requires MCP transports to
        # enter and exit their cancel scopes in the same task, even on timeout.
        requests = asyncio.Queue()

        async def serve():
            async with self.external:
                while (item := await requests.get()) is not None:
                    name, arguments, reply = item
                    result = await self.external.call(name, arguments)
                    reply.set_result(result)

        owner = asyncio.create_task(serve())

        async def call(name, arguments):
            reply = asyncio.get_running_loop().create_future()
            requests.put_nowait((name, arguments, reply))
            await asyncio.wait((owner, reply), return_when=asyncio.FIRST_COMPLETED)
            if owner.done():
                await owner
                raise RuntimeError("MCP 会话已结束")
            return reply.result()

        self.call_external = call
        try:
            yield
        except BaseException:
            owner.cancel()
            await asyncio.gather(owner, return_exceptions=True)
            raise
        else:
            requests.put_nowait(None)
            await owner
        finally:
            del self.call_external

    async def _execute(self, history, query):
        strategy = STRATEGIES.get(self.agent["strategy"])
        if not strategy:
            raise ValueError("未知工作流范式，请重新选择。")
        self.bus.publish(EventType.LOG, self.agent["strategy"] + " · " + self.cfg["model"])
        if self.cfg["code"] == "offline":
            return await self.offline(history, query, strategy.name)
        await self.ctx.load(self.summary_ref, self.resume_ref)
        library = await asyncio.to_thread(
            Library, self.skill_root or Path(__file__).resolve().parents[1]
        )
        self.skills = TaskSkills(self, library.items, library.root)
        query = await self.skills.prepare(query, self.ctx.handoff)
        messages = [
            {"role": "system", "content": self.agent["prompt"]},
            {"role": "user", "content": query},
        ]
        async with httpx.AsyncClient(timeout=60) as client, self.tool_session():
            self.model = ChatModel(self.cfg, client, self.controller.checkpoint)
            if self.memory:
                await self.controller.checkpoint()
                try:
                    self.ctx.memories = await asyncio.to_thread(
                        session_digest, self.memory, self.memory_index
                    )
                    if self.memory_index is None:
                        self.bus.publish(
                            EventType.MEMORY_INDEX, dump([key for _, key in self.ctx.memories])
                        )
                except MEMORY_ERRORS:
                    self.ctx.stats["memory_error"] = True
                await self.controller.checkpoint()
            try:
                answer = await strategy.execute(self, self.model, messages)
                await self.ctx.periodic(query, answer)
                return answer
            except BudgetStop as stop:
                if stop.args:
                    raise ValueError(str(stop)) from stop
                self.controller.handoff = True
                last = self.ctx.records[-1] if self.ctx.records else {}
                text = last.get("content", "")
                return (
                    (text + "\n\n" if text else "")
                    + "单任务 Token 用量已达到 90% 保护阈值，已保存中间结果。点击「继续任务」可在新任务中接续。"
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
