"""Execution strategies share the runtime's tool loop and request budget."""

import json
import re
from abc import ABC, abstractmethod

from .event_bus import EventType

REACT = "ReAct"
PLAN = "Plan-and-Execute"
REFLECTION = "Reflection"


class Strategy(ABC):
    @abstractmethod
    async def execute(self, runtime, model, messages):
        pass


class ReActStrategy(Strategy):
    name = REACT
    description = "按工具反馈逐轮决策，直到生成回答。"

    async def execute(self, runtime, model, messages):
        return await runtime.loop(model, messages, True)


class PlanExecuteStrategy(Strategy):
    name = PLAN
    description = "先生成最多三步计划，逐项调用模型和工具，最后汇总。"

    async def execute(self, runtime, model, messages):
        await runtime.step("制定计划")
        count = min(3, runtime.remaining - 1)
        instruction = (
            f"针对以上任务制定 1 至 {count} 个可执行步骤。可用工具：{runtime.allowed}。"
            '只输出 JSON 字符串数组，如 ["收集数据","核算结果"]。'
        )
        response = await runtime.ask(
            model, messages + [{"role": "user", "content": instruction}], reserve=count + 1
        )
        await runtime.controller.checkpoint()
        try:
            steps = json.loads(re.sub(r"^" + r"```(?:json)?\s*|```$", "", response["content"].strip()))
            if not (
                isinstance(steps, list)
                and 1 <= len(steps) <= count
                and all(isinstance(x, str) and x.strip() for x in steps)
            ):
                raise ValueError()
        except (ValueError, AttributeError, KeyError):
            raise ValueError("模型未生成有效计划，请重试或切换到 ReAct。")
        runtime.bus.publish(EventType.LOG, "计划\n" + "\n".join(steps))
        runtime.ctx.plan = steps
        for i, task in enumerate(steps, 1):
            runtime.ctx.current = i
            await runtime.controller.checkpoint()
            runtime.bus.publish(EventType.LOG, f"{i} / {len(steps)}  {task}")
            messages.append({"role": "user", "content": "仅执行这一步并返回结果：" + task})
            await runtime.loop(model, messages, False, reserve=len(steps) - i + 1)
        messages.append({"role": "user", "content": "根据以上步骤结果，直接回答最初的问题。"})

        return await runtime.loop(model, messages, True)


class ReflectionStrategy(Strategy):
    name = REFLECTION
    description = "先生成初稿，再复核事实与任务要求，最后修订。复核和修订不调用工具。"

    async def execute(self, runtime, model, messages):
        await runtime.loop(model, messages, False, phase="生成初稿", reserve=2)
        await runtime.step("复核初稿")
        messages.append(
            {
                "role": "user",
                "content": "根据原始问题和已有工具结果检查初稿的事实、遗漏及要求。仅列出需要修正的具体问题，若无则回复通过。",
            }
        )
        review = await runtime.ask(model, messages)
        await runtime.controller.checkpoint()
        if not (review.get("content") or "").strip() or review.get("tool_calls"):
            raise ValueError("复核未返回有效文本，请重试。")
        messages.extend(
            [
                review,
                {
                    "role": "user",
                    "content": "根据复核意见修订初稿。仅返回对原始问题的最终回答，保留已核实的信息，不虚构结果。",
                },
            ]
        )
        return await runtime.loop(model, messages, True, phase="修订回答", use_tools=False)


STRATEGIES = {s.name: s for s in (ReActStrategy(), PlanExecuteStrategy(), ReflectionStrategy())}
