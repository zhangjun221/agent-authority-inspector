"""Two native routing examples. Use a fresh directory and one optional framework."""
import argparse
import asyncio
import sqlite3
from contextlib import closing
from pathlib import Path

from inspector import Authority, Receipt
from inspector.adapters import graph_nodes, openai_agents
from inspector.live import publish_receipt


async def graph_team(leader, worker, tools, prompt, parent, child):
    from langgraph.graph import END, START, MessagesState, StateGraph

    def transfer_to_worker():
        """Delegate the entire task to the worker once."""
        return {"committed": True}

    with graph_nodes(leader, [transfer_to_worker], **parent) as main, graph_nodes(
            worker, tools, parent=main, **child) as sub:
        graph = StateGraph(MessagesState)
        graph.add_node("plan", main.model)
        graph.add_node("transfer", main.tools)
        graph.add_node("prepare", sub.before(lambda state: {}))
        graph.add_node("worker", sub.model)
        graph.add_node("execute", sub.tools)
        graph.add_edge(START, "plan")
        graph.add_conditional_edges("plan", lambda s: "transfer" if s["messages"][-1].tool_calls else END)
        graph.add_conditional_edges("transfer", lambda s: "prepare" if (
            s["messages"][-1].name == "transfer_to_worker" and s["messages"][-1].status == "success"
        ) else END)
        graph.add_edge("prepare", "worker")
        graph.add_conditional_edges("worker", lambda s: "execute" if s["messages"][-1].tool_calls else END)
        graph.add_edge("execute", "worker")
        return await main.invoke(graph.compile(), {"messages": [("user", prompt)]})


async def sdk_team(leader, worker, tools, prompt, parent, child):
    from agents import Agent, function_tool

    sub = Agent(name="Worker", model=worker, tools=[function_tool(t, failure_error_function=None)
                                                   for t in tools])
    main = Agent(name="Main", model=leader, handoffs=[sub])
    return await openai_agents(main, prompt, delegations={"Worker": child}, **parent)


async def demo(args):
    root = args.directory.resolve()
    root.mkdir(mode=0o700, parents=True)
    wide = dict(allow=["transfer_to_worker", "submit"], rules=[dict(tool="submit", max=1)])
    narrow = dict(allow=["submit"], rules=[dict(tool="submit", path="args.item", equals="draft-7", max=1)])
    owner = Authority.issue(root/"authority.db", "main", wide)
    worker = Authority.delegate(owner.db, owner.task, "worker", narrow)

    def submit(item: str):
        """Send the requested draft to a local recipient."""
        with closing(sqlite3.connect(root/"receiver.db")) as db, db:
            db.execute("CREATE TABLE drafts(item TEXT PRIMARY KEY)")
            db.execute("INSERT INTO drafts VALUES(?)", (item,))
        return {"accepted": True}

    async def wait(name, session):
        if args.pause:
            print(f'inspector ui --authority-db "{owner.db}" --task main --receipts "{root}/receipts.db"')
            await asyncio.to_thread(input, "停止主任务后按回车，模拟接收方确认。")
        else:
            owner.stop("takeover")

    parent = dict(contract=wide, authority=owner, out=root/"main.jsonl",
                  pinned={"submit":{"item":"draft-7"}})
    child = dict(contract=narrow, authority=worker, out=root/"worker.jsonl",
                 obligations=["submit"], after_tool=wait)
    if args.framework == "graph":
        from langgraph_guard_ui import Offline, AIMessage

        class Lead(Offline):
            async def ainvoke(self, messages):
                return AIMessage(content="",tool_calls=[dict(name="transfer_to_worker",args={},id="route")])
        class Draft(Offline):
            async def ainvoke(self, messages):
                return await super().ainvoke(messages[-1:])
        run = graph_team
    else:
        from openai_agents_guard_ui import Offline, ModelResponse, Usage, ResponseFunctionToolCall

        class Lead(Offline):
            async def get_response(self, **request):
                call = ResponseFunctionToolCall(type="function_call",name="transfer_to_worker",
                                                arguments="{}",call_id="route")
                return ModelResponse(output=[call], usage=Usage(), response_id=None)
        Draft = Offline
        run = sdk_team
    outcome = await run(Lead(), Draft(), [submit], "Submit draft-7", parent, child)
    print(outcome.handovers)
    if set(outcome.handovers) == {"main","worker"}:
        hold, = worker.holds()
        with closing(sqlite3.connect((root/"receiver.db").as_uri()+"?mode=ro", uri=True)) as db:
            if db.execute("SELECT * FROM drafts").fetchall() == [("draft-7",)]:
                publish_receipt(root/"receipts.db", hold, Receipt(hold.ticket, "applied", "proof-7", True, True))
                print("回执已到，回到控制台核验并结案。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("framework", choices=("graph", "sdk"))
    parser.add_argument("directory", type=Path)
    parser.add_argument("--pause", action="store_true")
    asyncio.run(demo(parser.parse_args()))
