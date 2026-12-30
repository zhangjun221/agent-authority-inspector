"""Run with langgraph installed. Optionally supply a trusted LangChain model factory."""
import asyncio
from langchain_core.messages import AIMessage
from langgraph.prebuilt import ToolNode

from inspector.adapters import langgraph
from _framework_demo import PROMPT, setup, show


class Offline:
    def bind_tools(self, tools):
        return self

    async def ainvoke(self, messages):
        if len(messages) == 1:
            return AIMessage(content="", tool_calls=[
                {"name": "submit", "id": "demo-1", "args": {"item": "draft-7"}}])
        return AIMessage(content="Awaiting independent verification.")


async def main():
    submit, options, model = setup()
    result = await langgraph(model or Offline(), ToolNode([submit]), [("user", PROMPT)], **options)
    show(result, options)


if __name__ == "__main__":
    asyncio.run(main())
