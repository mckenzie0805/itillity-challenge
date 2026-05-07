"""
backend/agents/_tool_loop.py — manual bound-tool execution loop.

Used by Analyst and Recommender. We deliberately avoid
`langchain.agents.create_agent` here because it has a tendency to hang or
loop unboundedly with our Azure deployment + tool schemas. A tight,
deterministic 2–3 round loop gives us predictable latency and cleaner
Langfuse traces (one LLM span per round).

why: every demo turn must finish in under ~30 seconds end-to-end. A bounded
loop with `max_rounds=3` and short-circuit on "no tool calls" caps latency
at roughly `max_rounds × LLM_round_latency`.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Iterable

from langchain_core.messages import (
    AIMessage,
    AnyMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.tools import BaseTool

logger = logging.getLogger(__name__)


def run_tool_loop(
    llm: Any,
    tools: Iterable[BaseTool],
    system_prompt: str,
    messages: list[AnyMessage],
    *,
    max_rounds: int = 3,
    callbacks: list | None = None,
    agent_name: str = "agent",
) -> list[AnyMessage]:
    """Run a deterministic tool-call loop and return the appended messages.

    Returns ONLY the new messages produced by this loop (not the full history).
    Caller is responsible for merging them into graph state.
    """
    tools_list = list(tools)
    tools_by_name = {t.name: t for t in tools_list}
    llm_with_tools = llm.bind_tools(tools_list)

    history: list[AnyMessage] = list(messages)
    new_messages: list[AnyMessage] = []
    cb_kwargs = {"callbacks": callbacks} if callbacks else {}

    for round_idx in range(max_rounds):
        prompt: list[AnyMessage] = [SystemMessage(content=system_prompt)] + history
        ai_msg: AIMessage = llm_with_tools.invoke(prompt, **cb_kwargs)
        history.append(ai_msg)
        new_messages.append(ai_msg)

        tool_calls = getattr(ai_msg, "tool_calls", None) or []
        if not tool_calls:
            logger.info(
                "[%s] round=%d done — no tool calls, returning",
                agent_name,
                round_idx,
            )
            return new_messages

        logger.info(
            "[%s] round=%d tool_calls=%s",
            agent_name,
            round_idx,
            [c.get("name") for c in tool_calls],
        )

        # Execute every tool call sequentially and append a ToolMessage for each.
        for call in tool_calls:
            name = call.get("name")
            args = call.get("args", {}) or {}
            tool_id = call.get("id", "")

            tool = tools_by_name.get(name)
            if tool is None:
                msg = ToolMessage(
                    content=json.dumps(
                        {
                            "ok": False,
                            "error": f"unknown tool {name!r}",
                            "hint": f"valid tools: {list(tools_by_name)}",
                        }
                    ),
                    tool_call_id=tool_id,
                )
                history.append(msg)
                new_messages.append(msg)
                continue

            try:
                result = tool.invoke(args)
            except Exception as exc:  # never raise to the agent
                logger.exception(
                    "[%s] tool %s failed: %s", agent_name, name, exc
                )
                result = {
                    "ok": False,
                    "error": str(exc)[:200],
                    "hint": "check args; tool raised an exception",
                }

            content = result if isinstance(result, str) else json.dumps(result, default=str)
            tool_msg = ToolMessage(content=content, tool_call_id=tool_id)
            history.append(tool_msg)
            new_messages.append(tool_msg)

    # If we exit the loop, force a final synthesis turn without tools so the
    # agent must produce a free-text answer.
    final_prompt: list[AnyMessage] = [
        SystemMessage(content=system_prompt),
        *history,
        HumanMessage(
            content=(
                "You have used the maximum tool budget. Produce a final answer "
                "for the operator now using only the information already gathered. "
                "Do NOT request more tool calls."
            )
        ),
    ]
    final_msg = llm.invoke(final_prompt, **cb_kwargs)
    new_messages.append(final_msg)
    logger.info("[%s] hit max_rounds=%d, forced synthesis", agent_name, max_rounds)
    return new_messages
