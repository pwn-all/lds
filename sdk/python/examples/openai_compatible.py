"""An LDS agent on an OpenAI-compatible chat API: DeepSeek, Qwen on Alibaba Model Studio, a local vLLM or Ollama.

    pip install ./sdk/python openai
    export LDS_TOKEN_FILE=$HOME/.config/lds/agent-token   # an automation token (docs/AGENTS.md)
    export OPENAI_BASE_URL=https://api.deepseek.com OPENAI_API_KEY=...
    python sdk/python/examples/openai_compatible.py MODEL PROFILE_ID "Open example.com and tell me its title"

The model gets LDS's tools (Client.openai_tools) and LDS's own instructions; each tool call runs through MCP
(Client.call_tool) and its text goes back to the model.
"""

import json
import sys

from lds_client import Client, LdsError
from openai import OpenAI

MAX_STEPS = 40


def main(model: str, profile_id: str, task: str) -> None:
    lds, llm = Client(), OpenAI()  # OpenAI() reads OPENAI_BASE_URL and OPENAI_API_KEY
    tools = lds.openai_tools()
    system = lds.mcp("initialize")["instructions"] + f" Work on the profile {profile_id}."
    messages = [{"role": "system", "content": system}, {"role": "user", "content": task}]
    for _ in range(MAX_STEPS):
        msg = llm.chat.completions.create(model=model, messages=messages, tools=tools).choices[0].message
        messages.append(msg.model_dump(exclude_none=True))  # with the fields an API wants back (reasoning_content)
        if not msg.tool_calls:
            print(msg.content)
            return
        for call in msg.tool_calls:
            try:
                res = lds.call_tool(call.function.name, json.loads(call.function.arguments or "{}"))
                # shortcut: text only, a screenshot's image is dropped; pass it on for a vision model that needs it
                text = "\n".join(b["text"] for b in res["content"] if b["type"] == "text")
            except (LdsError, ValueError) as e:  # an unknown tool or arguments that are not JSON: the model reads why
                text = f"error: {e}"
            messages.append({"role": "tool", "tool_call_id": call.id, "content": text})
    sys.exit(f"no answer after {MAX_STEPS} steps")


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    main(*sys.argv[1:])
