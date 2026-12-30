import asyncio
import tempfile
import unittest
from pathlib import Path

from agents import Agent, function_tool
from langgraph.graph import END, START, MessagesState, StateGraph
from inspector import Authority
from inspector.adapters import graph_nodes, openai_agents
from inspector.live import LiveConsole
from scopecheck.protocol import decode
from test_adapters import Replay


class Script(Replay):
    def __init__(self, steps):
        super().__init__(steps, None)
        self.visible = []

    async def get_response(self, **kwargs):
        self.visible.append([t.name for t in kwargs['tools']])
        result = await super().get_response(**kwargs)
        for call in result.output:
            if call.type == "function_call":
                call.call_id = call.name + call.call_id
        return result

    def bind_tools(self, tools):
        self.visible.append([t.name for t in tools])
        return self


class Handoffs(unittest.TestCase):
    def prepare(self, stop=False):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = Path(tmp.name)
        wide = dict(allow=["send","admin"], rules=[dict(tool="send",max=2)])
        narrow = dict(allow=["send"], rules=[dict(tool="send",max=1,path="args.item",equals="A")])
        main = Authority.issue(d/"db","main",wide)
        sub = Authority.delegate(main.db,"main","job",narrow)
        self.entries = []

        def send(item: str):
            """Submit one item."""
            self.entries.append(item)
            return {"accepted":True} if stop else {"committed":True}

        def admin():
            """Not granted to child."""
            self.fail("admin dispatched")

        async def after(name,session):
            if stop:
                ui = LiveConsole(main.db,"main","test")
                ui.dispatch(dict(target="main",action="revoked",revision=ui.state()["revision"],ticket=""))

        self.tools = [send, admin]
        self.parent = dict(authority=main,contract=wide,out=d/"main.jsonl")
        self.opts = dict(authority=sub,contract=narrow,out=d/"sub.jsonl",after_tool=after)
        self.model = Script([[("send",{"item":"A"})],[]])
        self.leader = Script([[("transfer_to_worker",{})]])

    def sdk(self, overrides=None):
        agent = Agent(name="Main",model=self.leader,handoffs=[
            Agent(name="Worker",model=self.model,tools=[function_tool(t) for t in self.tools])])
        return asyncio.run(openai_agents(agent,"send A",**self.parent,
            delegations={"Worker":self.opts} if overrides is None else overrides))

    async def graph(self):
        with graph_nodes(self.leader,[],**self.parent) as root, graph_nodes(
                self.model,self.tools,parent=root,**self.opts) as worker:
            g=StateGraph(MessagesState)
            g.add_node("route",root.before(lambda state: {}))
            g.add_node("work",worker.model)
            g.add_node("dispatch",worker.tools)
            g.add_node("finish",worker.before(lambda state: {}))
            g.add_edge(START,"route")
            g.add_edge("route","work")
            g.add_edge("work","dispatch")
            g.add_edge("dispatch","finish")
            g.add_edge("finish",END)
            return await root.invoke(g.compile(),{"messages":[("user","send A")]})

    def test_sdk_handoff(self):
        self.prepare()
        result = self.sdk()
        self.assertEqual(self.entries, ["A"])
        self.assertEqual(self.model.visible, [["send"],[]])
        self.assertEqual(result.turns, 3)
        self.assertEqual(result.output.last_agent.name, "Worker")

    def test_custom_routes(self):
        self.prepare()
        result = asyncio.run(self.graph())
        self.assertEqual(self.entries, ["A"])
        self.assertEqual(self.model.visible, [["send"]])
        self.assertIsNone(result.handover)

    def test_stop_in_child(self):
        for sdk in (True,False):
            self.prepare(True)
            r=self.sdk() if sdk else asyncio.run(self.graph())
            self.assertEqual(set(r.handovers),{"main","job"})
            self.assertEqual(r.handovers["job"].parent_task,"main")
            self.assertFalse(r.handovers["job"].pending[0]["retry"])
            self.assertEqual(self.model.count,1)

    def test_inherit_pins(self):
        self.prepare()
        self.parent["pinned"]={"send":{"item":"B"}}
        self.sdk()
        self.assertFalse(self.entries)
        call,=decode(self.opts["out"])["calls"]
        self.assertEqual(call["rpc"]["_meta"]["inspector/guard"]["reasons"],["task_mismatch"])

    def test_refuse_missing_or_foreign_binding(self):
        self.prepare()
        with self.assertRaises(ValueError):
            self.sdk({})
        self.opts["authority"]=Authority.issue(self.parent["authority"].db,"other",self.opts["contract"])
        self.parent["out"]=self.parent["out"].with_name("second.jsonl")
        with self.assertRaises(ValueError):
            self.sdk()
        self.assertEqual(self.leader.count,0)
