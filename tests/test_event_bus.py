import unittest

from agent_studio.desktop import Worker, new_agent
from agent_studio.event_bus import EventBus, EventType
from agent_studio.runtime import REACT, Runtime


class BusTests(unittest.TestCase):
    def test_filter_order_and_unsubscribe(self):
        bus = EventBus()
        seen = []

        def first(kind, data):
            seen.append(("first", data))
            remove()

        bus.subscribe(EventType.TOKEN, first)
        remove = bus.subscribe(None, lambda kind, data: seen.append(("all", data)))
        bus.publish(EventType.LOG, "step")
        bus.publish(EventType.TOKEN, "A")
        remove()
        bus.publish(EventType.TOKEN, "B")
        self.assertEqual(seen, [("all", "step"), ("first", "A"), ("all", "A"), ("first", "B")])

    def test_faulty_subscriber(self):
        bus = EventBus()
        seen = []

        def broken(kind, data):
            raise ValueError(data)

        bus.subscribe(EventType.LOG, broken)
        bus.subscribe(None, lambda kind, data: seen.append(data))
        with self.assertLogs("agent_studio.event_bus", level="ERROR") as logs:
            bus.publish(EventType.LOG, "private text")
        self.assertEqual(seen, ["private text"])
        self.assertNotIn("private text", "".join(logs.output))


class BusIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_runtime_shared_bus(self):
        bus = EventBus()
        events = []
        tools = []
        bus.subscribe(None, lambda kind, data: events.append((kind, data)))
        bus.subscribe(EventType.TOOL_COMPLETED, lambda _, data: tools.append(data))
        cfg = {"code": "offline", "model": "test", "stream": False}
        runtime = Runtime(new_agent("助手", REACT), cfg, ["calculator"], bus)
        answer = await runtime.run([], "计算 12*3")
        self.assertEqual(events[0], (EventType.STATE, "运行中"))
        self.assertEqual(events[-1], (EventType.STATE, "已完成"))
        self.assertIn((EventType.TOKEN, answer), events)
        self.assertEqual(len(tools), 1)
        self.assertIn("36", tools[0])

    async def test_worker_detaches_on_failure(self):
        async def job(bus):
            bus.publish(EventType.LOG, "one")
            raise ValueError("test")

        worker = Worker(job, 1)
        events = []
        worker.event.connect(lambda k, v: events.append((k, v)))
        with self.assertRaises(ValueError):
            await worker.supervise()
        worker.bus.publish(EventType.LOG, "late")
        other = Worker(job, 1)
        other.bus.publish(EventType.LOG, "other")
        self.assertEqual(events, [("log", "one")])
