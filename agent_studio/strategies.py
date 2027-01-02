"""Per-run LangGraph orchestration. Context owns history and compression."""

import asyncio
import json
import re
from dataclasses import dataclass
from typing import TypedDict

from langgraph.errors import NodeCancelledError
from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context

from .event_bus import EventType

REACT = "ReAct"
PLAN = "Plan-and-Execute"
REFLECTION = "Reflection"


class AgentState(TypedDict):
    # Replace the list on update: appending would restore evicted tool groups.
    messages: list[dict]
    steps: list[str]
    index: int


@dataclass(frozen=True)
class Strategy:
    name: str
    description: str

    async def execute(self, runtime, model, messages):
        # Keep user messages local, even if LangSmith is enabled in the environment.
        config = {"recursion_limit": 3 * runtime.remaining + 8}
        with tracing_context(enabled=False):
            graph = RunGraph(runtime, model).compile(self.name)
            try:
                result = await graph.ainvoke(
                    {"messages": messages, "steps": [], "index": 0}, config=config
                )
            except NodeCancelledError as exc:
                # RunController distinguishes cancellation from model failures.
                raise asyncio.CancelledError from exc
        return result["messages"][-1]["content"]


class RunGraph:
    def __init__(self, runtime, model):
        self.runtime = runtime
        self.model = model
        self.graph = StateGraph(AgentState)

    def compile(self, strategy):
        graph = self.graph
        if strategy == PLAN:
            graph.add_node("plan", self.plan)
            graph.add_node("advance", self.advance)
            graph.add_edge(START, "plan")
            graph.add_edge("plan", "advance")
            graph.add_conditional_edges("advance", self.next_phase, ["execute", "answer"])
            self.add_phase("execute", "执行计划步骤", target="advance")
            self.add_phase("answer", "生成回答", final=True)
        elif strategy == REFLECTION:
            graph.add_edge(START, "draft")
            self.add_phase("draft", "生成初稿", reserve=2, target="review")
            graph.add_node("review", self.review_draft)
            graph.add_edge("review", "revise")
            self.add_phase("revise", "修订回答", final=True, tools=False)
        else:
            graph.add_edge(START, "answer")
            self.add_phase("answer", "生成回答", final=True)

        return graph.compile()

    def add_phase(self, name, label, *, final=False, tools=True, reserve=0, target=END):
        runtime, model, graph = self.runtime, self.model, self.graph

        async def infer(state: AgentState):
            keep = len(state["steps"]) - state["index"] + 1 if name == "execute" else reserve
            if runtime.remaining <= keep:
                raise ValueError("模型调用上限不足以完成后续步骤，请提高上限。")
            await runtime.step(label)
            live = state["messages"].copy()
            msg = await runtime.ask(
                model,
                live,
                runtime.definitions if tools else None,
                runtime.token if final else None,
                reserve=max(2, keep),
                keep=keep,
            )
            await runtime.controller.checkpoint()
            if msg.get("skill_choice") or msg.get("resource_choice"):
                if runtime.remaining <= keep:
                    raise ValueError("模型调用上限不足以使用技能。")
                if final:
                    runtime.bus.publish(EventType.RESET)
                for skill, path in msg.get("resource_choice", []):
                    await runtime.skills.resources.read(skill, path)
                for key in msg.get("skill_choice", []):
                    await runtime.skills.load(key, "自动")
                return await infer({**state, "messages": live})
            if msg.get("tool_calls"):
                if not tools:
                    raise ValueError("修订阶段不能调用工具。")
                if runtime.remaining <= keep:
                    raise ValueError("模型调用上限不足，未执行本轮工具。")
            elif not (msg.get("content") or "").strip():
                raise ValueError("模型未返回文本，请检查模型或工具支持。")
            return {"messages": [*live, msg]}

        async def run_tools(state: AgentState):
            live = state["messages"].copy()
            await runtime.execute_tools(live, final)
            return {"messages": live}

        def route(state: AgentState):
            return "tools" if state["messages"][-1].get("tool_calls") else "done"

        graph.add_node(name, infer)
        if tools:
            tool_node = name + "_tools"
            graph.add_node(tool_node, run_tools)
            graph.add_conditional_edges(name, route, {"tools": tool_node, "done": target})
            graph.add_edge(tool_node, name)
        else:
            graph.add_edge(name, target)

    async def plan(self, state: AgentState):
        runtime, model = self.runtime, self.model
        messages = state["messages"]
        await runtime.step("制定计划")
        count = min(3, runtime.remaining - 1)
        instruction = f"针对以上任务制定 1 至 {count} 个可执行步骤。可用工具：{runtime.allowed}。"
        if runtime.skills.pending:
            instruction += (
                '本轮有技能目录，仅输出 JSON 对象 {"skills":[],"steps":["步骤"]}，'
                "skills 填适用的技能标识，最多 3 个，不需要时留空。"
            )
        else:
            instruction += '只输出 JSON 字符串数组，如 ["收集数据","核算结果"]。'
        response = await runtime.ask(
            model,
            messages + [{"role": "user", "content": instruction}],
            reserve=count + 1,
            planning=True,
        )
        await runtime.controller.checkpoint()
        try:
            steps = json.loads(re.sub(r"^" + r"```(?:json)?\s*|```$", "", response["content"].strip()))
            chosen = []
            if runtime.skills.pending and isinstance(steps, dict):
                chosen, steps = steps.get("skills", []), steps["steps"]
                if (
                    not isinstance(chosen, list)
                    or len(chosen) > 3
                    or not all(isinstance(k, str) for k in chosen)
                ):
                    raise ValueError
            if not (
                isinstance(steps, list)
                and 1 <= len(steps) <= count
                and all(isinstance(x, str) and x.strip() for x in steps)
            ):
                raise ValueError()
        except (ValueError, AttributeError, KeyError, TypeError):
            raise ValueError("模型未生成有效计划，请重试或切换到 ReAct。")
        for key in chosen:
            await runtime.skills.load(key, "自动")
        runtime.bus.publish(EventType.LOG, "计划\n" + "\n".join(steps))
        runtime.ctx.plan = steps
        return {"steps": steps}

    async def advance(self, state: AgentState):
        runtime = self.runtime
        await runtime.controller.checkpoint()
        i, steps = state["index"], state["steps"]
        if i < len(steps):
            runtime.ctx.current = i + 1
            runtime.bus.publish(EventType.LOG, f"{i + 1} / {len(steps)}  {steps[i]}")
            prompt = "仅执行这一步并返回结果：" + steps[i]
        else:
            prompt = "根据以上步骤结果，直接回答最初的问题。"
        return {
            "messages": [*state["messages"], {"role": "user", "content": prompt}],
            "index": i + 1,
        }

    @staticmethod
    def next_phase(state: AgentState):
        return "execute" if state["index"] <= len(state["steps"]) else "answer"

    async def review_draft(self, state: AgentState):
        runtime, model = self.runtime, self.model
        messages = state["messages"].copy()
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
        return {"messages": messages}


STRATEGIES = {
    REACT: Strategy(REACT, "按工具反馈逐轮决策，直到生成回答。"),
    PLAN: Strategy(PLAN, "先生成最多三步计划，逐项调用模型和工具，最后汇总。"),
    REFLECTION: Strategy(
        REFLECTION, "先生成初稿，再复核事实与任务要求，最后修订。复核和修订不调用工具。"
    ),
}
