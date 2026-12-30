"""Optional integration suite. Uses the real framework loops and fixed model outputs."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from agents import Agent, Model, ModelResponse, Usage, function_tool
from langchain_core.messages import AIMessage
from langgraph.prebuilt import ToolNode
from openai.types.responses import ResponseFunctionToolCall, ResponseOutputMessage, ResponseOutputText

from inspector import Authority
from inspector.adapters import langgraph, openai_agents
from inspector.live import LiveConsole
from scopecheck.protocol import decode

POLICY = {"allow": ["send", "note"], "rules": [
    {"tool": "send", "path": "args.amount", "equals": 30, "max": 1},
    {"tool": "note", "max": 1, "min": 1},
]}
PAY = ("send", {"item": "A", "amount": 30})
NOTE = ("note", {"item": "A"})


class Replay(Model):
    def __init__(self, steps, interrupt):
        self.steps, self.interrupt = iter(steps), interrupt
        self.count = 0

    def next(self):
        self.count += 1
        if self.interrupt:
            self.interrupt()
        return next(self.steps, [])

    def bind_tools(self, tools):
        return self

    async def ainvoke(self, messages):
        items = [dict(name=n, args=a, id=f"c{self.count}-{i}") for i,(n,a) in enumerate(self.next())]
        return AIMessage(content="" if items else "done", tool_calls=items)

    def stream_response(self, *args, **kwargs):
        raise NotImplementedError

    async def get_response(self, **kwargs):
        out = [ResponseFunctionToolCall(type="function_call", name=n,
            arguments=json.dumps(a), call_id=f"c{self.count}-{i}") for i,(n,a) in enumerate(self.next())]
        if not out:
            out = [ResponseOutputMessage(id="final", type="message", status="completed", role="assistant",
                   content=[ResponseOutputText(type="output_text", text="done", annotations=[])])]
        return ModelResponse(output=out, usage=Usage(), response_id=None)


class NativeLoops(unittest.TestCase):
    def loop(self, framework, steps, *, stop=None, amount=30, pending=False):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        auth = Authority.issue(root/"db", "demo", POLICY)
        actual = []

        async def send(item: str, amount: int):
            """Send to the chosen item."""
            actual.append((item,amount))
            return {"accepted":True} if pending else {"committed":True}

        def note(item: str):
            """Record an independent note."""
            actual.append(item)
            return {"committed":True}

        async def after(name, session):
            if stop in ("takeover", "revoked"):
                auth.stop(stop)

        if stop == "before":
            auth.stop("revoked")
        model = Replay(steps, (lambda: auth.stop("takeover")) if stop == "during" else None)
        opts = dict(authority=auth, contract=POLICY, out=root/"trace.jsonl",
                    pinned={"send": {"item": "A", "amount": amount}}, after_tool=after)
        if framework == "sdk":
            agent = Agent(name="test", model=model, tools=[function_tool(send), function_tool(note)])
            orig = agent.tools[0].on_invoke_tool
            result = asyncio.run(openai_agents(agent, "run", **opts))
            self.assertIs(agent.tools[0].on_invoke_tool, orig)
        else:
            result = asyncio.run(langgraph(model, ToolNode([send,note]), [("user","run")], **opts))
        self.assertEqual(model.count, result.turns)
        self.view = LiveConsole(auth.db,"demo","desk").state()
        self.calls = decode(opts["out"])["calls"]
        return result, actual

    def test_normal(self):
        for fw in ("sdk","graph"):
            result, effects = self.loop(fw, [[PAY],[NOTE]])
            self.assertEqual(effects,[("A",30),"A"])
            self.assertEqual(result.turns,3)
            self.assertIsNone(result.handover)
            self.assertEqual(self.view["holds"][0]["state"],"consumed")

    def test_pin_and_recovery(self):
        for fw in ("sdk","graph"):
            result, effects = self.loop(fw, [[("send",dict(item="A",amount=80))],[PAY],[NOTE]],amount=80)
            self.assertEqual(effects,["A"])
            self.assertEqual(result.requests[0].difference, {"amount_increment":50})
            self.assertEqual(result.requests[0].retained[0]["tool"],"note")
            decision = self.calls[1]["rpc"]["_meta"]["inspector/guard"]
            self.assertEqual(decision["reasons"],["task_mismatch"])
            self.assertEqual(decision["checks"][0]["phase"],"session")
            self.assertEqual(self.view["events"][-1]["requests"][0]["evidence"],"L4")

    def test_parallel_duplicate(self):
        for fw in ("sdk","graph"):
            _, effects = self.loop(fw, [[PAY,PAY]])
            self.assertEqual(effects,[("A",30)])
            self.assertEqual(len(self.view["holds"]),1)

    def test_before_and_during_inference(self):
        for fw in ("sdk","graph"):
            for when,count in (("before",0),("during",1)):
                result, effects = self.loop(fw, [[PAY]], stop=when)
                self.assertEqual(result.turns,count)
                self.assertIsNotNone(result.handover)
                self.assertFalse(effects)
                self.assertFalse(self.calls)

    def test_pending_stop(self):
        for fw in ("sdk","graph"):
            for action in ("revoked","takeover"):
                result, effects = self.loop(fw, [[PAY],[NOTE]], stop=action,pending=True)
                self.assertEqual(result.turns,1)
                self.assertEqual(effects,[("A",30)])
                self.assertEqual(result.handover.reason,action)
                self.assertFalse(result.handover.pending[0]["retry"])
                self.assertTrue(self.view["events"][-1]["handover"])
                self.assertEqual(self.view["status"],action)

    def test_unsettled_blocks_other_writes(self):
        for fw in ("sdk","graph"):
            _, effects = self.loop(fw, [[PAY],[NOTE]],pending=True)
            self.assertEqual(effects,[("A",30)])
            self.assertEqual(self.view["holds"][0]["state"],"pending")
