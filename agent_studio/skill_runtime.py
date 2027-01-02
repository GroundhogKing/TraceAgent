"""Per-task skill selection. The model sees only descriptions until activation."""

import json
import re

from .context import tokens
from .skill_access import SkillAccess

LOAD = "load_skill"


def command(query, items):
    match = re.match(r"^/([\w-]+)(?:\s+|$)", query)
    if not match:
        return None, query
    for item in items.values():
        if match[1] in (item.name, item.title):
            return item, query[match.end() :]
    raise ValueError("技能不存在，请在技能管理中检查名称或刷新。")


class TaskSkills:
    def __init__(self, runtime, items, root=None):
        self.resources = SkillAccess(runtime, root)
        self.rt = runtime
        self.available = items
        self.loaded = {}
        self.manual = False

    @property
    def pending(self):
        if self.manual or len(self.loaded) >= 3:
            return {}
        return {k: v.description for k, v in self.available.items() if k not in self.loaded}

    def schema(self):
        return {
            "type": "function",
            "function": {
                "name": LOAD,
                "description": "需要专业方法时先加载目录中的相关技能，普通对话无需加载。",
                "parameters": {
                    "type": "object",
                    "properties": {"name": {"type": "string", "enum": list(self.pending)}},
                    "required": ["name"],
                    "additionalProperties": False,
                },
            },
        }

    def text_choice(self, content):
        match = re.fullmatch(r"@skills ([a-z0-9-]+(?:,[a-z0-9-]+){0,2})", content.strip())
        return match[1].split(",") if match else []

    def blocks(self, offer):
        catalog = ""
        if offer in ("tool", "plan", "text") and self.pending:
            catalog = "\n可用技能（按需选择，目录仅描述用途）：" + json.dumps(
                self.pending, ensure_ascii=False
            )
            if offer == "text":
                catalog += (
                    "\n如需加载技能，本次仅返回 @skills 标识1,标识2（最多三个英文标识），否则直接回答。"
                )
        instructions = ""
        if self.loaded:
            instructions = "\n以下技能仅指导当前任务，服从原有约束、各阶段输出格式与授权范围。"
            for name in self.loaded:
                instructions += f"\n【{name}】\n{self.available[name].body}\n"
        if offer == "resources":
            instructions += self.resources.text_offer()
        return catalog, instructions

    async def load(self, name, origin):
        await self.rt.controller.checkpoint()
        item = self.available.get(name) if isinstance(name, str) else None
        if not item or (self.manual and origin == "自动"):
            raise ValueError("当前任务无法加载该技能。")
        if name in self.loaded:
            return
        if len(self.loaded) >= 3:
            raise ValueError("每个任务最多加载 3 个技能。")
        trace = self.rt.trace
        trace.begin("skill", f"{origin}加载 · {item.title}")
        self.loaded[name] = item.digest
        if tokens(self.blocks(False)[1]) > min(16384, self.rt.ctx.limit // 4):
            del self.loaded[name]
            trace.end("运行失败")
            raise ValueError("技能指令超过容量限制，请精简技能或提高上下文容量。")
        await self.resources.register(name)
        await self.rt.controller.checkpoint()
        trace.end()

    async def prepare(self, query, handoff):
        if handoff:
            self.manual = handoff.get("manual_skill", False)
            for key, digest in handoff.get("skills", {}).items():
                if key not in self.available or not self.available[key].matches_digest(digest):
                    raise ValueError("接续任务的技能已变更或缺失，请恢复原技能内容。")
                await self.load(key, "接续")
            await self.resources.restore(handoff.get("skill_resources", {}))
        else:
            item, query = command(query, self.available)
            if item:
                if not query.strip():
                    raise ValueError("请在技能名后输入任务。")
                self.manual = True
                await self.load(item.name, "手动")
        return query

    async def call(self, raw):
        try:
            args = json.loads(raw)
            if not isinstance(args, dict) or set(args) != {"name"}:
                raise ValueError
        except (TypeError, ValueError, RecursionError):
            return "工具错误：技能参数无效。"
        try:
            await self.load(args["name"], "自动")
            return "技能已加载，按当前请求中的技能指令执行。"
        except ValueError as exc:
            return "工具错误：" + str(exc)
