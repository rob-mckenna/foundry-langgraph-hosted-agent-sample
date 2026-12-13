import asyncio
import os
import shutil
import stat
import subprocess
import sys
import threading
from pathlib import Path

import httpx
import pytest
from agent_framework import AgentSession
from langchain_core.messages import AIMessage, HumanMessage
from langchain_openai import ChatOpenAI
from starlette.testclient import TestClient

import aca_hosted.app as foundry_app

ROOT = Path(__file__).resolve().parents[1]


def _chat_completion(content: str = "ok") -> dict:
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "created": 0,
        "model": "gpt-4.1-mini",
        "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": content}}],
    }


def _route_http_to(monkeypatch, handler) -> None:
    """Route the httpx clients that build_foundry_model creates to an in-memory handler."""
    transport = httpx.MockTransport(handler)

    class MockClient(httpx.Client):
        def __init__(self, **kwargs):
            super().__init__(transport=transport, **kwargs)

    class MockAsyncClient(httpx.AsyncClient):
        def __init__(self, **kwargs):
            super().__init__(transport=transport, **kwargs)

    monkeypatch.setattr(foundry_app.httpx, "Client", MockClient)
    monkeypatch.setattr(foundry_app.httpx, "AsyncClient", MockAsyncClient)


def _build_azure_openai_model(monkeypatch, **env) -> dict:
    captured = {}
    sentinel_credential = object()

    class DummyAzureChatOpenAI:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    for name in (
        "FOUNDRY_HOSTING_ENVIRONMENT",
        "AZURE_OPENAI_ENDPOINT",
        "AZURE_AI_TOKEN_AUDIENCE",
        "AZURE_OPENAI_TOKEN_AUDIENCE",
        "AZURE_AI_API_VERSION",
        "FOUNDRY_PROJECT_NAME",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AZURE_AI_MODEL_DEPLOYMENT_NAME", "gpt-4.1-mini")
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(foundry_app, "build_credential", lambda: sentinel_credential)
    monkeypatch.setattr(foundry_app, "AzureChatOpenAI", DummyAzureChatOpenAI)
    monkeypatch.setattr(
        foundry_app,
        "get_bearer_token_provider",
        lambda credential, scope: lambda: f"token::{scope}" if credential is sentinel_credential else "unexpected",
    )

    assert isinstance(foundry_app.build_foundry_model(), DummyAzureChatOpenAI)
    return captured


def test_build_foundry_model_uses_azure_endpoint_and_token_provider(monkeypatch) -> None:
    kwargs = _build_azure_openai_model(
        monkeypatch, FOUNDRY_PROJECT_ENDPOINT="https://project.example.test/api/projects/my-project"
    )

    assert kwargs["azure_endpoint"] == "https://project.example.test"
    assert kwargs["azure_deployment"] == "gpt-4.1-mini"
    assert kwargs["api_version"] == "2024-10-21"
    assert kwargs["azure_ad_token_provider"]() == "token::https://cognitiveservices.azure.com/.default"


def test_build_foundry_model_reconstructs_project_endpoint_from_project_name(monkeypatch) -> None:
    kwargs = _build_azure_openai_model(
        monkeypatch,
        FOUNDRY_PROJECT_ENDPOINT="https://acct.services.ai.azure.com/",
        FOUNDRY_PROJECT_NAME="my-project",
    )

    assert kwargs["azure_endpoint"] == "https://acct.services.ai.azure.com/api/projects/my-project"
    assert kwargs["azure_ad_token_provider"]() == "token::https://cognitiveservices.azure.com/.default"


def test_foundry_audience_override_does_not_change_azure_openai_audience(monkeypatch) -> None:
    kwargs = _build_azure_openai_model(
        monkeypatch,
        FOUNDRY_PROJECT_ENDPOINT="https://project.example.test/api/projects/my-project",
        AZURE_AI_TOKEN_AUDIENCE="https://custom-ai.example/.default",
    )
    assert kwargs["azure_ad_token_provider"]() == "token::https://cognitiveservices.azure.com/.default"

    kwargs = _build_azure_openai_model(
        monkeypatch,
        FOUNDRY_PROJECT_ENDPOINT="https://project.example.test/api/projects/my-project",
        AZURE_OPENAI_TOKEN_AUDIENCE="https://custom-aoai.example/.default",
    )
    assert kwargs["azure_ad_token_provider"]() == "token::https://custom-aoai.example/.default"


def _foundry_hosted_model(monkeypatch, handler, token_provider, audience: str | None = None) -> tuple[ChatOpenAI, list]:
    scopes = []

    def token_provider_factory(credential, scope):
        scopes.append(scope)
        return token_provider

    monkeypatch.delenv("AZURE_OPENAI_ENDPOINT", raising=False)
    monkeypatch.delenv("FOUNDRY_PROJECT_NAME", raising=False)
    if audience is None:
        monkeypatch.delenv("AZURE_AI_TOKEN_AUDIENCE", raising=False)
    else:
        monkeypatch.setenv("AZURE_AI_TOKEN_AUDIENCE", audience)
    monkeypatch.setenv("FOUNDRY_HOSTING_ENVIRONMENT", "1")
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "https://acct.services.ai.azure.com/api/projects/my-project/")
    monkeypatch.setenv("AZURE_AI_MODEL_DEPLOYMENT_NAME", "gpt-4.1-mini")
    monkeypatch.setattr(foundry_app, "build_credential", lambda: object())
    monkeypatch.setattr(foundry_app, "get_bearer_token_provider", token_provider_factory)
    _route_http_to(monkeypatch, handler)

    model = foundry_app.build_foundry_model()
    assert isinstance(model, ChatOpenAI)
    return model, scopes


def test_build_foundry_model_uses_project_openai_v1_endpoint_when_foundry_hosted(monkeypatch) -> None:
    tokens = iter(["token-1", "token-2"])
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=_chat_completion())

    model, scopes = _foundry_hosted_model(monkeypatch, handler, lambda: next(tokens))

    assert model.invoke("hi").content == "ok"
    model.invoke("again")

    assert scopes == ["https://ai.azure.com/.default"]
    assert str(requests[0].url) == "https://acct.services.ai.azure.com/api/projects/my-project/openai/v1/chat/completions"
    assert requests[0].headers["Authorization"] == "Bearer token-1"
    assert requests[1].headers["Authorization"] == "Bearer token-2"
    assert b'"model":"gpt-4.1-mini"' in requests[0].content.replace(b" ", b"")


def test_foundry_hosted_async_client_fetches_token_off_the_event_loop(monkeypatch) -> None:
    token_threads = []
    requests = []

    def token_provider() -> str:
        token_threads.append(threading.current_thread())
        return "async-token"

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=_chat_completion("async ok"))

    model, scopes = _foundry_hosted_model(
        monkeypatch, handler, token_provider, audience="https://custom-ai.example/.default"
    )

    assert asyncio.run(model.ainvoke("hi")).content == "async ok"

    assert scopes == ["https://custom-ai.example/.default"]
    assert requests[0].headers["Authorization"] == "Bearer async-token"
    assert token_threads and threading.main_thread() not in token_threads


def test_main_wraps_graph_in_responses_host_server(monkeypatch) -> None:
    captured = {}
    sentinel_model = object()
    sentinel_graph = object()

    class DummyServer:
        def __init__(self, agent, **kwargs):
            captured["agent"] = agent
            captured["kwargs"] = kwargs

        def run(self, port):
            captured["port"] = port

    monkeypatch.setattr(foundry_app, "build_foundry_model", lambda: sentinel_model)
    monkeypatch.setattr(
        foundry_app,
        "build_graph",
        lambda model=None, checkpointer=None: sentinel_graph if model is sentinel_model else None,
    )
    monkeypatch.setattr(foundry_app, "ResponsesHostServer", DummyServer)
    monkeypatch.setenv("PORT", "9091")

    foundry_app.main()

    assert isinstance(captured["agent"], foundry_app.LangGraphHostedAgent)
    assert captured["agent"]._graph is sentinel_graph
    assert captured["kwargs"] == {"history_source": "agent"}
    assert captured["port"] == 9091


class EchoGraph:
    async def ainvoke(self, state, config):
        return {"messages": [*state["messages"], AIMessage(content=f"echo: {state['messages'][-1].content}")]}


def _test_client(monkeypatch, graph) -> TestClient:
    """Build the server through create_server(), the same path main() uses."""
    monkeypatch.setattr(foundry_app, "build_foundry_model", lambda: object())
    monkeypatch.setattr(foundry_app, "build_graph", lambda model=None, checkpointer=None: graph)
    # Skip SDK console logging/OTel exporters, which outlive the test and write to closed streams.
    return TestClient(foundry_app.create_server(configure_observability=None))


def test_hosted_agent_serves_responses_through_real_host_server(monkeypatch) -> None:
    client = _test_client(monkeypatch, EchoGraph())

    response = client.post("/responses", json={"input": "What is the status of claim CLM-1001?"})

    body = response.json()
    assert response.status_code == 200
    assert body.get("error") is None
    assert body["output"][0]["content"][0]["text"] == "echo: What is the status of claim CLM-1001?"


def test_store_false_request_fails_cleanly_without_breaking_the_server(monkeypatch, caplog) -> None:
    # The hosting SDK only honors store=false for RawAgent; custom agents get a failed response.
    client = _test_client(monkeypatch, EchoGraph())

    with caplog.at_level("CRITICAL", logger="agent_framework_foundry_hosting"):
        rejected = client.post("/responses", json={"input": "Status of CLM-1001?", "store": False})
    follow_up = client.post("/responses", json={"input": "Status of CLM-1001?"}).json()

    assert rejected.status_code == 200
    assert "store=false" in rejected.json()["error"]["message"]
    assert follow_up.get("error") is None
    assert follow_up["output"][0]["content"][0]["text"] == "echo: Status of CLM-1001?"


def test_hosted_agent_keeps_context_for_previous_response_id_follow_ups(monkeypatch) -> None:
    calls = []

    class RecordingGraph:
        async def ainvoke(self, state, config):
            calls.append([(type(m).__name__, m.content) for m in state["messages"]])
            return {"messages": [*state["messages"], AIMessage(content=f"answer {len(calls)}")]}

    client = _test_client(monkeypatch, RecordingGraph())

    first = client.post("/responses", json={"input": "What is the status of claim CLM-1001?"}).json()
    second = client.post(
        "/responses", json={"input": "Who was the provider?", "previous_response_id": first["id"]}
    ).json()
    # Forking from the first response again must not see the second turn.
    fork = client.post(
        "/responses", json={"input": "How much was it?", "previous_response_id": first["id"]}
    ).json()

    assert second.get("error") is None and fork.get("error") is None
    assert calls[0] == [(HumanMessage.__name__, "What is the status of claim CLM-1001?")]
    assert calls[1] == [
        ("HumanMessage", "What is the status of claim CLM-1001?"),
        ("AIMessage", "answer 1"),
        ("HumanMessage", "Who was the provider?"),
    ]
    assert calls[2] == [
        ("HumanMessage", "What is the status of claim CLM-1001?"),
        ("AIMessage", "answer 1"),
        ("HumanMessage", "How much was it?"),
    ]


def test_hosted_agent_streams_updates_and_final_response() -> None:
    agent = foundry_app.LangGraphHostedAgent(EchoGraph())
    session = agent.create_session()

    async def consume():
        stream = agent.run("Status of CLM-1001?", stream=True, session=session)
        updates = [update async for update in stream]
        return updates, await stream.get_final_response()

    updates, final = asyncio.run(consume())

    assert "".join(update.text for update in updates) == "echo: Status of CLM-1001?"
    assert final.text == "echo: Status of CLM-1001?"
    assert session.state[foundry_app._TRANSCRIPT_KEY][-1] == {
        "role": "assistant",
        "content": "echo: Status of CLM-1001?",
    }


def test_hosted_agent_does_not_save_empty_answers() -> None:
    class EmptyAnswerGraph:
        async def ainvoke(self, state, config):
            return {"messages": [*state["messages"], AIMessage(content="")]}

    agent = foundry_app.LangGraphHostedAgent(EmptyAnswerGraph())
    session = AgentSession()

    asyncio.run(agent.run("Status of CLM-1001?", session=session))

    assert session.state[foundry_app._TRANSCRIPT_KEY] == [{"role": "user", "content": "Status of CLM-1001?"}]


def test_hosted_agent_caps_transcript_at_max_messages() -> None:
    agent = foundry_app.LangGraphHostedAgent(EchoGraph())
    session = AgentSession()
    session.state[foundry_app._TRANSCRIPT_KEY] = [
        {"role": "user" if i % 2 == 0 else "assistant", "content": f"m{i}"}
        for i in range(foundry_app._MAX_TRANSCRIPT_MESSAGES)
    ]

    asyncio.run(agent.run("newest", session=session))

    transcript = session.state[foundry_app._TRANSCRIPT_KEY]
    assert len(transcript) == foundry_app._MAX_TRANSCRIPT_MESSAGES
    assert transcript[0]["content"] == "m2"
    assert transcript[-2:] == [
        {"role": "user", "content": "newest"},
        {"role": "assistant", "content": "echo: newest"},
    ]


def _stub_azd_path(tmp_path: Path) -> str:
    """Prepend stubs so the hook never reads a real azd environment or calls Azure."""
    for name, body in (("azd", "#!/bin/sh\nexit 1\n"), ("az", "#!/bin/sh\necho unexpected az call >&2\nexit 1\n")):
        stub = tmp_path / name
        stub.write_text(body, newline="\n")
        stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
        (tmp_path / f"{name}.cmd").write_text("@exit /b 1\n")
    return f"{tmp_path}{os.pathsep}{os.environ.get('PATH', '')}"


@pytest.mark.parametrize("shell", ["bash", "pwsh"])
def test_grant_hook_warns_and_succeeds_without_agent_principal(tmp_path, shell) -> None:
    executable = shutil.which(shell)
    if executable is None:
        pytest.skip(f"{shell} is not available")
    if shell == "bash" and sys.platform == "win32" and "system32" in executable.lower():
        pytest.skip("WSL bash cannot run Windows paths")

    env = {k: v for k, v in os.environ.items() if k != "AGENT_CLAIMS_FOUNDRY_AGENT_INSTANCE_IDENTITY_PRINCIPAL_ID"}
    env["PATH"] = _stub_azd_path(tmp_path)
    script = ROOT / "scripts" / ("grant-agent-model-access.sh" if shell == "bash" else "grant-agent-model-access.ps1")
    command = [executable, str(script)] if shell == "bash" else [executable, "-NoProfile", "-NonInteractive", "-File", str(script)]

    result = subprocess.run(command, check=False, cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120)

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert "WARNING: AGENT_CLAIMS_FOUNDRY_AGENT_INSTANCE_IDENTITY_PRINCIPAL_ID is not set" in output
