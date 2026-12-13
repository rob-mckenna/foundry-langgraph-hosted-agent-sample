import asyncio
import os
import uuid
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Generator, Mapping
from typing import Any

import httpx
from agent_framework import (
    AgentResponse,
    AgentResponseUpdate,
    AgentSession,
    Message,
    ResponseStream,
)
from azure.identity import get_bearer_token_provider
from dotenv import load_dotenv
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_openai import AzureChatOpenAI, ChatOpenAI

try:
    from langchain_azure_ai.agents.hosting import ResponsesHostServer
except ImportError:  # pragma: no cover - compatibility fallback for current package layout.
    from agent_framework_foundry_hosting import ResponsesHostServer

from claims_agent.azure_auth import build_credential
from claims_agent.graph import build_graph

load_dotenv()

_TRANSCRIPT_KEY = "claims_transcript"
_MAX_TRANSCRIPT_MESSAGES = 40
# Default token audiences. The project-scoped OpenAI v1 endpoint used by Foundry hosted agents
# requires ai.azure.com tokens; account-level Azure OpenAI endpoints (ACA-hosted, managed
# identity) require cognitiveservices tokens. Each path has its own override variable so that
# overriding one never silently breaks the other.
_FOUNDRY_PROJECT_AUDIENCE = "https://ai.azure.com/.default"
_AZURE_OPENAI_AUDIENCE = "https://cognitiveservices.azure.com/.default"


class LangGraphHostedAgent:
    """Adapter wrapping a compiled LangGraph graph for Foundry's SupportsAgentRun protocol."""

    def __init__(self, graph: Any) -> None:
        self._graph = graph
        self.id = "claims-status-inquiry-agent"
        self.name = "Claims Status Inquiry Agent"
        self.description = "A claims processing assistant for health insurance payors."

    def run(
        self,
        messages: Any = None,
        *,
        stream: bool = False,
        session: "AgentSession | None" = None,
        function_invocation_kwargs: "Mapping[str, Any] | None" = None,
        client_kwargs: "Mapping[str, Any] | None" = None,
        **kwargs: Any,
    ) -> "AgentResponse | ResponseStream[AgentResponseUpdate, AgentResponse]":
        if stream:
            # The hosting server always calls run(stream=True) and iterates the returned stream.
            async def _updates() -> AsyncIterator[AgentResponseUpdate]:
                response = await self._run(messages, session)
                for update in response.to_updates():
                    yield update

            return ResponseStream(_updates(), finalizer=AgentResponse.from_updates)
        return self._run(messages, session)

    async def _run(self, messages: Any, session: "AgentSession | None") -> AgentResponse:
        user_text = ""
        if isinstance(messages, str):
            user_text = messages
        elif isinstance(messages, list):
            for m in messages:
                if hasattr(m, "contents") and m.contents:
                    for c in m.contents:
                        if isinstance(c, str):
                            user_text = c
                        elif hasattr(c, "text"):
                            user_text = c.text
        elif hasattr(messages, "contents"):
            for c in messages.contents:
                if isinstance(c, str):
                    user_text = c
                elif hasattr(c, "text"):
                    user_text = c.text

        session = session or self.create_session()
        # With history_source="agent" the host only sends the new input, but it persists this
        # session per response/conversation and reloads it for previous_response_id or
        # conversation follow-ups. Keeping the transcript in session.state (plain JSON) lets
        # follow-ups survive restarts and replicas, and forks get the history of their parent.
        # Only user and final assistant text is replayed; tool calls and tool results are not
        # stored, so follow-ups re-run tools when they need fresh data.
        transcript = list(session.state.get(_TRANSCRIPT_KEY, []))
        history = [
            HumanMessage(content=item["content"]) if item["role"] == "user" else AIMessage(content=item["content"])
            for item in transcript
        ]
        result = await self._graph.ainvoke(
            {"messages": [*history, HumanMessage(content=user_text)]},
            config={"configurable": {"thread_id": str(uuid.uuid4())}},
        )

        response_text = ""
        for msg in reversed(result["messages"]):
            if isinstance(msg, AIMessage) and msg.content:
                response_text = msg.content if isinstance(msg.content, str) else str(msg.content)
                break

        transcript.append({"role": "user", "content": user_text})
        if response_text:
            transcript.append({"role": "assistant", "content": response_text})
        session.state[_TRANSCRIPT_KEY] = transcript[-_MAX_TRANSCRIPT_MESSAGES:]

        return AgentResponse(
            messages=[Message("assistant", [response_text])],
            response_id=f"resp_{uuid.uuid4().hex[:16]}",
        )

    def create_session(self, *, session_id: str | None = None) -> AgentSession:
        return AgentSession(session_id=session_id)

    def get_session(self, service_session_id: str, *, session_id: str | None = None) -> AgentSession:
        return AgentSession(service_session_id=service_session_id, session_id=session_id)


class _BearerTokenAuth(httpx.Auth):
    """Sets a fresh Entra bearer token on every request; the provider caches and refreshes tokens."""

    def __init__(self, token_provider: Callable[[], str]) -> None:
        self._token_provider = token_provider

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response, None]:
        request.headers["Authorization"] = f"Bearer {self._token_provider()}"
        yield request

    async def async_auth_flow(self, request: httpx.Request) -> AsyncGenerator[httpx.Request, httpx.Response]:
        # The sync credential may do network I/O on refresh; keep it off the event loop.
        token = await asyncio.to_thread(self._token_provider)
        request.headers["Authorization"] = f"Bearer {token}"
        yield request


def build_foundry_model() -> BaseChatModel:
    # Determine the correct endpoint for model calls.
    # In Foundry Hosted Agent mode (FOUNDRY_HOSTING_ENVIRONMENT=1), the runtime sets a full
    # project FOUNDRY_PROJECT_ENDPOINT and the agent identity only has project-scoped model
    # access, which is served by the project's OpenAI v1 endpoint with an ai.azure.com token.
    # Older runtimes set only the base URL plus FOUNDRY_PROJECT_NAME.
    # In ACA-hosted mode, the user-assigned identity has Cognitive Services OpenAI User
    # on the account, so the base URL works directly.
    project_name = os.environ.get("FOUNDRY_PROJECT_NAME")
    is_foundry_hosted = os.environ.get("FOUNDRY_HOSTING_ENVIRONMENT") == "1"
    raw_endpoint = os.environ.get(
        "AZURE_OPENAI_ENDPOINT",
        os.environ.get("FOUNDRY_PROJECT_ENDPOINT", ""),
    ).rstrip("/")

    base_endpoint = raw_endpoint.split("/api/projects")[0]
    deployment = os.environ.get("AZURE_AI_MODEL_DEPLOYMENT_NAME", "gpt-4.1")
    credential = build_credential()

    if is_foundry_hosted and "/api/projects" in raw_endpoint:
        audience = os.environ.get("AZURE_AI_TOKEN_AUDIENCE", _FOUNDRY_PROJECT_AUDIENCE)
        auth = _BearerTokenAuth(get_bearer_token_provider(credential, audience))
        return ChatOpenAI(
            model=deployment,
            base_url=f"{raw_endpoint}/openai/v1",
            # The OpenAI client requires a key; _BearerTokenAuth replaces the Authorization header.
            api_key="entra-bearer-token",
            http_client=httpx.Client(auth=auth),
            http_async_client=httpx.AsyncClient(auth=auth),
        )

    if project_name and "/api/projects" not in raw_endpoint:
        # Hosted agent: runtime gives base URL only; reconstruct project-scoped path
        endpoint = f"{base_endpoint}/api/projects/{project_name}"
    elif "/api/projects" in raw_endpoint:
        # ACA-hosted: full project endpoint provided, strip for account-level access
        endpoint = base_endpoint
    else:
        # Standalone or explicit AZURE_OPENAI_ENDPOINT
        endpoint = base_endpoint

    api_version = os.environ.get("AZURE_AI_API_VERSION", "2024-10-21")
    # Managed identities on account-level endpoints require the cognitiveservices audience.
    # AZURE_AI_TOKEN_AUDIENCE only applies to the Foundry project v1 path above.
    audience = os.environ.get("AZURE_OPENAI_TOKEN_AUDIENCE", _AZURE_OPENAI_AUDIENCE)
    token_provider = get_bearer_token_provider(credential, audience)
    return AzureChatOpenAI(
        azure_endpoint=endpoint,
        azure_deployment=deployment,
        api_version=api_version,
        azure_ad_token_provider=token_provider,
    )


def create_server(**server_kwargs: Any) -> ResponsesHostServer:
    # Each turn replays the session transcript, so no LangGraph checkpointer is needed.
    graph = build_graph(model=build_foundry_model())
    # The agent owns conversation history via the host-persisted AgentSession state.
    return ResponsesHostServer(LangGraphHostedAgent(graph), history_source="agent", **server_kwargs)


def main() -> None:
    create_server().run(port=int(os.environ.get("PORT", "8088")))


if __name__ == "__main__":
    main()
