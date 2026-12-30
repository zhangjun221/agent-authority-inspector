"""Opt-in, serial framework runs. Both SDKs are optional and imported only at use."""
import asyncio
import json
import inspect
from contextlib import ExitStack, contextmanager
from copy import copy
from dataclasses import dataclass, field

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
    handovers: dict = field(default_factory=dict)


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
        self.members = [self]

    def attach(self, parent):
        root, child = parent.tools.gate.authority, self.tools.gate.authority
        if root.db != child.db or child.parent != root.task:
            raise ValueError("Expected a direct delegated child in the same database")
        for name, fingerprint in parent.session._pinned.items():
            if name in self.session.tools and self.session._pinned.setdefault(name, fingerprint) != fingerprint:
                raise ValueError("Child changed a pinned operation")
        self.members = parent.members
        if any(m.tools.gate.authority.task == child.task for m in self.members):
            raise ValueError("Duplicate delegation")
        self.members.append(self)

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
            for member in self.members:
                member.session.briefing()
                member.monitor.emit("handover" if member.session.handover else event, turn=member.turns)
        stopped = {m.tools.gate.authority.task: m.session.handover for m in self.members if m.session.handover}
        return Outcome(result, sum(m.turns for m in self.members), self.session.handover,
                       tuple(r for m in self.members for r in m.session.escalations()), stopped)


@contextmanager
def _connect(framework, *, out, contract, authority, observe=(), **scope):
    with guard(out, contract=contract, authority=authority, observe=observe) as tools:
        yield _Run(tools, framework, **scope)


class GraphNodes:
    """Keep application edges, routing and state. Use one instance per task run."""

    def __init__(self, run, model, tools):
        self.run, self.model, self.tools = run, model, tools

    def before(self, node):
        """Check a trusted state-only routing node on entry and exit."""
        async def checked(state):
            self.run.check()
            result = node(state)
            if inspect.isawaitable(result):
                result = await result
            self.run.check()
            return result
        return checked

    async def invoke(self, graph, *args, **kwargs):
        return await self.run.finish(lambda: graph.ainvoke(*args, **kwargs))


@contextmanager
def graph_nodes(model, tools, *, parent=None, max_turns=6, messages_key="messages", **settings):
    """Wrap an async model node and a standard native ToolNode inside a caller-owned graph."""
    from langchain_core.messages import ToolMessage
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
            return await bound.ainvoke(state[messages_key])
        if run.turns >= max_turns:
            run.check()
            raise RuntimeError("Model turn limit")
        return {messages_key: [await run.infer(predict)]}

    if isinstance(tools, ToolNode):
        if getattr(tools, "_wrap_tool_call", None) or getattr(tools, "_awrap_tool_call", None):
            raise ValueError("Use plain tools. Existing ToolNode middleware cannot be discarded.")
        tools = list(tools.tools_by_name.values())
    with _connect("LangGraph", **settings) as run:
        if parent is not None:
            run.attach(parent.run)
        node = ToolNode(tools, awrap_tool_call=intercept, handle_tool_errors=False,
                        messages_key=messages_key)
        run.tools.register((n, t.get_input_jsonschema()) for n,t in node.tools_by_name.items()
                           if n in run.session.tools)
        yield GraphNodes(run, choose, node)


async def langgraph(model, tools, messages, *, max_turns=6, **settings):
    from langgraph.graph import END, START, MessagesState, StateGraph

    with graph_nodes(model, tools, max_turns=max_turns, **settings) as nodes:
        graph = StateGraph(MessagesState)
        graph.add_node("model", nodes.model)
        graph.add_node("tools", nodes.tools)
        graph.add_edge(START, "model")
        graph.add_conditional_edges("model", lambda s: "tools" if s["messages"][-1].tool_calls else END)
        graph.add_edge("tools", "model")
        return await nodes.invoke(graph.compile(), {"messages": messages},
                                  {"recursion_limit": 2 * max_turns + 2})


def _bind(agent, run, config, transfers):
    from agents import FunctionTool, Model

    if agent.mcp_servers or any(not isinstance(t, FunctionTool) or getattr(t, "_is_agent_tool", False)
                                for t in agent.tools):
        raise ValueError("Only local function tools are supported")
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

    local = [t for t in agent.tools if t.name in run.session.tools]
    run.tools.register((t.name,t.params_json_schema) for t in local)
    return agent.clone(model=CheckedModel(), tools=[wrap(t) for t in local], handoffs=transfers)


async def openai_agents(agent, prompt, *, max_turns=6, context=None, delegations=None, **settings):
    """Bind each native Agent target by name to a pre-issued, direct child."""
    from agents import Agent, RunConfig, Runner, handoff
    from agents.exceptions import UserError
    from agents.extensions.handoff_filters import remove_all_tools

    config = RunConfig(tracing_disabled=True)
    remaining = dict(delegations or {})
    with ExitStack() as stack:
        def connect(opts):
            return stack.enter_context(_connect("OpenAI Agents SDK", **opts))

        def transfer(target, parent):
            if not isinstance(target, Agent) or target.name not in remaining:
                raise ValueError("Each handoff needs a unique Agent target and child settings")
            child = connect(remaining.pop(target.name))
            child.attach(parent)

            def enabled(ctx, owner):
                return child.session.briefing()["state"] == "active"

            def enter(ctx):
                parent.check()
                child.check()
                parent.monitor.emit("transfer", target=child.tools.gate.authority.task)

            return handoff(bind(target, child), on_handoff=enter, is_enabled=enabled,
                           input_filter=remove_all_tools, failure_error_function=None)

        def bind(current, member):
            transfers = [transfer(t, member) for t in current.handoffs]
            return _bind(current, member, config, transfers)

        run = connect(settings)
        bound = bind(agent, run)
        if remaining:
            raise ValueError("Unmatched child settings")

        async def execute():
            try:
                return await Runner.run(bound, prompt, context=context, max_turns=max_turns,
                                        run_config=config)
            except UserError as exc:
                if isinstance(exc.__cause__, _Stop) and any(m.session.handover for m in run.members):
                    raise _Stop from exc
                raise

        return await run.finish(execute)
