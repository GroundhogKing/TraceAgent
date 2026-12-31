"""Graph scheduling must preserve the application-level budgets and lifetimes."""

import asyncio
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from agent_studio.desktop import new_agent
from agent_studio.event_bus import EventBus, EventType
from agent_studio.mcp_tools import alias
from agent_studio.runtime import PLAN, REACT, REFLECTION, Runtime
from agent_studio.state_machine import RunState
from agent_studio.storage import SessionStore
from tests.test_strategies import CONFIG


def tool_request(name="calculator"):
    return {
        "role": "assistant",
        "tool_calls": [{"id": "a", "function": {"name": name, "arguments": '{"expression":"3+1"}'}}],
    }


class GraphTests(unittest.IsolatedAsyncioTestCase):
    async def test_plan_tools_return_to_correct_step_and_final(self):
        agent = dict(new_agent("plan", PLAN), limit=6, tools=["calculator"])
        rt = Runtime(agent, CONFIG, ["calculator"], EventBus())
        replies = iter(['["first","second"]', None, "4", "done", None, "answer"])
        seen = []

        async def ask(model, messages, tools, token):
            seen.append((rt.ctx.current, bool(token), messages[-1]["content"]))
            reply = next(replies)
            return tool_request() if reply is None else {"role": "assistant", "content": reply}

        with patch("agent_studio.runtime.ChatModel.ask", ask):
            self.assertEqual(await rt.run([], "query"), "answer")
        self.assertEqual([step for step, _, _ in seen[1:]], [1, 1, 2, 2, 2])
        self.assertEqual([stream for _, stream, _ in seen], [False] * 4 + [True] * 2)
        self.assertEqual((seen[2][2], seen[5][2], rt.remaining), ("4", "4", 0))

    async def test_draft_reserves_review_and_revision(self):
        rt = Runtime(dict(new_agent("draft", REFLECTION), limit=3), CONFIG, [], EventBus())
        with (
            patch("agent_studio.runtime.ChatModel.ask", return_value=tool_request()),
            patch.object(rt, "execute_tools") as tools,
            self.assertRaisesRegex(ValueError, "未执行本轮工具"),
        ):
            await rt.run([], "query")
        tools.assert_not_awaited()

    async def test_budget_handoff_and_restore(self):
        bus = EventBus()
        refs = []
        bus.subscribe(EventType.CHECKPOINT, lambda k, v: refs.append(json.loads(v)))
        agent = dict(new_agent("budget", REACT), context_k=32)
        rt = Runtime(agent, CONFIG, [], bus)

        async def ask(model, messages, tools, token):
            model.usage = {"total_tokens": 32 * 1024 * 9}
            return {"role": "assistant", "content": "partial"}

        with TemporaryDirectory() as root:
            store = SessionStore(Path(root), "a" * 32, "b" * 32)
            with patch("agent_studio.runtime.ChatModel.ask", ask):
                await rt.run([], "goal", store=store)
            self.assertEqual(rt.controller.state, RunState.HANDOFF)
            self.assertEqual(len(refs), 1)
            resumed = Runtime(agent, CONFIG, [], bus)
            store = SessionStore(Path(root), "a" * 32, "c" * 32)
            with patch("agent_studio.runtime.ChatModel.ask", return_value={"content": "ok"}) as request:
                answer = await resumed.run([], "continue", store=store, resume=refs[0])
            self.assertEqual(answer, "ok")
            self.assertIn("partial", str(request.await_args.args[0]))

    async def test_cancel_during_mcp_closes_in_owner_task(self):
        tool = {"name": "slow", "schema": {"type": "object"}, "description": "mock"}
        server = {"id": "m", "name": "mock", "enabled": True, "tools": [tool]}
        key = alias(server, tool)
        rt = Runtime(dict(new_agent("cancel", REACT), tools=[key]), CONFIG, [], EventBus(), [server])
        started = asyncio.Event()
        tasks = []

        async def slow(name, args):
            tasks.append(asyncio.current_task())
            rt.external.stack.callback(lambda: tasks.append(asyncio.current_task()))
            started.set()
            await asyncio.Event().wait()

        with (
            patch("agent_studio.runtime.ChatModel.ask", return_value=tool_request(key)),
            patch.object(rt.external, "call", slow),
        ):
            run = asyncio.create_task(rt.run([], "query"))
            try:
                await asyncio.wait_for(started.wait(), 5)
            finally:
                run.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(run, 5)
        self.assertEqual(rt.controller.state, RunState.CANCELLED)
        self.assertEqual(len(tasks), 2)
        self.assertIs(tasks[0], tasks[1])
