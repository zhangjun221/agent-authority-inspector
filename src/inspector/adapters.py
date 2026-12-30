"""Opt-in, serial framework runs. Both SDKs are optional and imported only at use."""
import asyncio
import json
from contextlib import contextmanager
from copy import copy
from dataclasses import dataclass

from scopecheck.wire import unique
from .guard import Blocked, guard
from .live import Monitor
from .session import Session


@dataclass(frozen=True)
class Outcome:
    output: object
    turns: int
    handover: object
    requests: tuple


class _Stop(Exception):
    pass


def _body(value):
    if isinstance(value, str):
        try:
            return json.loads(value, object_pairs_hook=unique)
        except ValueError:
            pass
    return value


class _Run:
    def __init__(self, tools, framework, after_tool=None, **scope):
        self.tools = tools
        self.session = Session(tools, **scope)
        self.monitor = Monitor(self.session, framework)
        self.lock = asyncio.Lock()
        self.after_tool = after_tool
        self.turns = 0

    def check(self):
        brief = self.session.briefing()
        if self.session.handover:
            raise _Stop
        return brief

    async def infer(self, invoke):
        self.check()
        self.monitor.emit("model", turn=self.turns + 1)
        brief = self.check()
        self.turns += 1
        reply = await invoke(brief)
        self.check()
        return reply

    async def call(self, name, args, execute):
        async with self.lock:
            self.check()
            offset = len(self.tools.gate.history)
            self.monitor.emit("dispatch", tool=name)
            try:
                value = await self.tools.invoke(self.session, name, args, execute)
            except Blocked as exc:
                value = self.session.denial(exc)
            finally:
                if len(self.tools.gate.history) > offset:
                    event = self.tools.gate.history[-1]
                    self.monitor.call({"event": event, "note": event["rpc"]["_meta"]["inspector/guard"]})
            if len(self.tools.gate.history) == offset:
                self.check()
                raise RuntimeError("Missing Guard decision")
            if self.after_tool:
                await self.after_tool(name, self.session)
            self.check()
            return value, self.tools.gate.history[-1]["rpc"]["_meta"]["inspector/guard"]["action"] == "forwarded"

    async def finish(self, run):
        result = None
        event = "end"
        try:
            self.check()
            result = await run()
            self.check()
        except _Stop:
            result = None
        except BaseException:
            event = "failed"
            raise
        finally:
            self.monitor.emit("handover" if self.session.handover else event, turn=self.turns)
        return Outcome(result, self.turns, self.session.handover, self.session.escalations())


@contextmanager
def _connect(framework, *, out, contract, authority, observe=(), **scope):
    with guard(out, contract=contract, authority=authority, observe=observe) as tools:
        yield _Run(tools, framework, **scope)


async def langgraph(model, tools, messages, *, max_turns=6, **settings):
    """Run a LangGraph MessagesState loop with a native ToolNode and serial admission."""
    from langchain_core.messages import ToolMessage
    from langgraph.graph import END, START, MessagesState, StateGraph
    from langgraph.prebuilt import ToolNode

    async def intercept(request, handler):
        call = request.tool_call
        sent = []

        async def dispatch(args):
            reply = await handler(request.override(tool_call=dict(call, args=args)))
            if not isinstance(reply, ToolMessage) or reply.status == "error":
                raise ValueError("Expected a successful ToolMessage")
            sent.append(reply)
            return _body(reply.content)

        value, forwarded = await run.call(call["name"], call["args"], dispatch)
        if forwarded:
            return sent[0]
        return ToolMessage(content=json.dumps(value, ensure_ascii=False), status="error",
                           name=call["name"], tool_call_id=call["id"])

    async def choose(state):
        async def predict(brief):
            active = [t for n,t in node.tools_by_name.items() if n in brief["active"]]
            bound = model.bind_tools(active) if active else model
            return await bound.ainvoke(state["messages"])
        if run.turns >= max_turns:
            run.check()
            raise RuntimeError("Model turn limit")
        return {"messages": [await run.infer(predict)]}

    if isinstance(tools, ToolNode):
        if getattr(tools, "_wrap_tool_call", None) or getattr(tools, "_awrap_tool_call", None):
            raise ValueError("Use plain tools. Existing ToolNode middleware cannot be discarded.")
        tools = list(tools.tools_by_name.values())
    node = ToolNode(tools, awrap_tool_call=intercept, handle_tool_errors=False)
    graph = StateGraph(MessagesState)
    graph.add_node("model", choose)
    graph.add_node("tools", node)
    graph.add_edge(START, "model")
    graph.add_conditional_edges("model", lambda s: "tools" if s["messages"][-1].tool_calls else END)
    graph.add_edge("tools", "model")
    app = graph.compile()
    with _connect("LangGraph", **settings) as run:
        run.tools.register((n, t.get_input_jsonschema()) for n,t in node.tools_by_name.items())
        return await run.finish(lambda: app.ainvoke({"messages": messages},
                                                   {"recursion_limit": 2 * max_turns + 2}))


async def openai_agents(agent, prompt, *, max_turns=6, context=None, **settings):
    """Wrap one Agent and its native function tools. No hosted tools, handoffs or streams."""
    from agents import FunctionTool, Model, RunConfig, Runner
    from agents.exceptions import UserError

    if agent.handoffs or agent.mcp_servers or any(not isinstance(t, FunctionTool) or
            getattr(t, "_is_agent_tool", False) for t in agent.tools):
        raise ValueError("Only local function tools on one Agent are supported")
    config = RunConfig(tracing_disabled=True)
    delegate = agent.model if isinstance(agent.model, Model) else config.model_provider.get_model(agent.model)

    class CheckedModel(Model):
        async def get_response(self, system_instructions, input, model_settings, tools,
                               output_schema, handoffs, tracing, **extra):
            async def predict(brief):
                return await delegate.get_response(
                    system_instructions=system_instructions, input=input, model_settings=model_settings,
                    tools=[t for t in tools if t.name in brief["active"]], output_schema=output_schema,
                    handoffs=handoffs, tracing=tracing, **extra)
            return await run.infer(predict)

        def stream_response(self, *args, **kwargs):
            raise NotImplementedError("Streaming is not mediated")

    def wrap(tool):
        wrapped = copy(tool)

        async def invoke(ctx, raw):
            args = json.loads(raw, object_pairs_hook=unique)
            if type(args) is not dict:
                raise ValueError("Expected a JSON object")
            async def dispatch(bound):
                return _body(await tool.on_invoke_tool(ctx, json.dumps(bound, allow_nan=False)))
            value, _ = await run.call(tool.name, args, dispatch)
            return value

        wrapped.on_invoke_tool = invoke
        return wrapped

    with _connect("OpenAI Agents SDK", **settings) as run:
        run.tools.register((t.name,t.params_json_schema) for t in agent.tools)
        bound = agent.clone(model=CheckedModel(), tools=[wrap(t) for t in agent.tools])

        async def execute():
            try:
                return await Runner.run(bound, prompt, context=context, max_turns=max_turns,
                                        run_config=config)
            except UserError as exc:
                # The SDK wraps exceptions from function tools. Only unwrap our own stop.
                if isinstance(exc.__cause__, _Stop) and run.session.handover:
                    raise _Stop from exc
                raise

        return await run.finish(execute)
