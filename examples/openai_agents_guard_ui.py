"""Run with openai-agents installed. Optionally supply your own SDK Model factory."""
import asyncio
from agents import Agent, Model, ModelResponse, Usage, function_tool
from openai.types.responses import ResponseFunctionToolCall, ResponseOutputMessage, ResponseOutputText

from inspector.adapters import openai_agents
from _framework_demo import PROMPT, setup, show


class Offline(Model):
    def stream_response(self, *args, **kwargs):
        raise NotImplementedError

    async def get_response(self, **request):
        if request["tools"]:
            item = ResponseFunctionToolCall(type="function_call", name="submit",
                arguments='{"item":"draft-7"}', call_id="demo-1")
        else:
            item = ResponseOutputMessage(id="demo-2", type="message", role="assistant", status="completed",
                content=[ResponseOutputText(type="output_text", text="Awaiting verification.", annotations=[])])
        return ModelResponse(output=[item], usage=Usage(), response_id=None)


async def main():
    submit, options, model = setup()
    agent = Agent(name="Editor", model=model or Offline(), tools=[function_tool(submit)])
    result = await openai_agents(agent, PROMPT, **options)
    show(result, options)


if __name__ == "__main__":
    asyncio.run(main())
