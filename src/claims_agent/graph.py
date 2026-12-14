import os
from typing import Any

from azure.identity import get_bearer_token_provider
from langchain_core.messages import AIMessage, SystemMessage
from langchain_openai import AzureChatOpenAI, ChatOpenAI
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode
from openai import BadRequestError

from claims_agent.azure_auth import build_credential
from claims_agent.prompts import CLAIMS_ASSISTANT_SYSTEM_PROMPT
from claims_agent.state import ClaimsAgentState
from claims_agent.tools import CLAIMS_TOOLS

_FILTER_REFUSAL = "I'm sorry, I can't help with that request. Please try a different question."
_AZURE_FILTERED_COMPLETION = (
    "Azure has not provided the response due to a content filter being triggered"
)


def _raise_safe_tool_error(error: Exception) -> str:
    raise RuntimeError("Tool invocation failed") from None


def _build_default_model() -> AzureChatOpenAI:
    azure_endpoint = os.getenv("AZURE_OPENAI_ENDPOINT", "").strip().rstrip("/")
    azure_deployment = os.getenv("AZURE_OPENAI_DEPLOYMENT", "").strip()
    if not azure_endpoint or not azure_deployment:
        raise RuntimeError(
            "Azure OpenAI configuration is required. Set AZURE_OPENAI_ENDPOINT and AZURE_OPENAI_DEPLOYMENT, then run az login before starting the agent."
        )

    credential = build_credential()
    token_provider = get_bearer_token_provider(
        credential,
        "https://ai.azure.com/.default",
    )
    return AzureChatOpenAI(
        azure_deployment=azure_deployment,
        azure_endpoint=azure_endpoint,
        azure_ad_token_provider=token_provider,
        api_version="2024-12-01-preview",
    )


def build_graph(
    model: ChatOpenAI | Any | None = None,
    checkpointer: Any | None = None,
    *,
    sanitize_errors: bool = False,
):
    configured_model = (model or _build_default_model()).bind_tools(CLAIMS_TOOLS)
    tool_node = (
        ToolNode(CLAIMS_TOOLS, handle_tool_errors=_raise_safe_tool_error)
        if sanitize_errors else ToolNode(CLAIMS_TOOLS)
    )

    def call_model(state: ClaimsAgentState) -> dict:
        try:
            response = configured_model.invoke(
                [SystemMessage(content=CLAIMS_ASSISTANT_SYSTEM_PROMPT), *state["messages"]]
            )
        except BadRequestError as exc:
            if exc.code != "content_filter":
                if sanitize_errors:
                    raise RuntimeError("Model invocation failed") from None
                raise
            return {"messages": [AIMessage(content=_FILTER_REFUSAL)]}
        except ValueError as exc:
            # AzureChatOpenAI raises this exact error for filtered completions.
            if str(exc) != _AZURE_FILTERED_COMPLETION:
                if sanitize_errors:
                    raise RuntimeError("Model invocation failed") from None
                raise
            return {"messages": [AIMessage(content=_FILTER_REFUSAL)]}
        except Exception:
            if sanitize_errors:
                raise RuntimeError("Model invocation failed") from None
            raise
        if response.response_metadata.get("finish_reason") == "content_filter":
            response = AIMessage(content=_FILTER_REFUSAL)
        return {"messages": [response]}

    def route_after_agent(state: ClaimsAgentState) -> str:
        last_message = state["messages"][-1]
        if isinstance(last_message, AIMessage) and last_message.tool_calls:
            return "tools"
        return "__end__"

    builder = StateGraph(ClaimsAgentState)
    builder.add_node("agent", call_model)
    builder.add_node("tools", tool_node)
    builder.add_edge(START, "agent")
    builder.add_conditional_edges(
        "agent",
        route_after_agent,
        {"tools": "tools", "__end__": END},
    )
    builder.add_edge("tools", "agent")
    return builder.compile(checkpointer=checkpointer)
