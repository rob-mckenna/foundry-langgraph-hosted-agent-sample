import asyncio
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import threading
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest
import yaml
from langchain_azure_ai.agents.hosting import run as hosting_cli
from langchain_openai import AzureChatOpenAI, ChatOpenAI
from langgraph.constants import TAG_NOSTREAM
from langgraph.graph.state import CompiledStateGraph

import aca_hosted.app as foundry_app
import aca_hosted.server as hosted_server

ROOT = Path(__file__).resolve().parents[1]


def test_langgraph_config_resolves_with_hosting_cli(monkeypatch, mock_llm):
    import langchain_openai

    import claims_agent.azure_auth as auth

    monkeypatch.delenv("FOUNDRY_HOSTING_ENVIRONMENT", raising=False)
    monkeypatch.delenv("APPLICATIONINSIGHTS_CONNECTION_STRING", raising=False)
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://example.test")
    monkeypatch.setattr(auth, "build_credential", lambda: object())
    monkeypatch.setattr(langchain_openai, "AzureChatOpenAI", lambda **kwargs: mock_llm)
    monkeypatch.setitem(sys.modules, "aca_hosted.app", foundry_app)

    graphs = hosting_cli._read_graphs(ROOT / "langgraph.json")
    assert len(graphs) == 1
    _, target = hosting_cli._select_graph(graphs, None)
    graph = hosting_cli._load_graph(target, ROOT)

    assert isinstance(graph, CompiledStateGraph)
    assert graph.checkpointer is None
    assert graph.invoke({"messages": [("user", "hello")]})["messages"][-1].content


def test_host_launch_paths_use_privacy_safe_server(monkeypatch, mock_llm):
    env = yaml.safe_load((ROOT / "agent.yaml").read_text())
    assert env["startupCommand"] == "python -m aca_hosted.server --protocol responses"
    dockerfile = (ROOT / "deployment" / "aca-hosted" / "Dockerfile").read_text()
    commands = [line.partition(" ")[2] for line in dockerfile.splitlines() if line.startswith("CMD ")]
    assert len(commands) == 1
    assert json.loads(commands[0]) == ["python", "-m", "aca_hosted.server", "--protocol", "responses"]
    bicep = (ROOT / "infra" / "bicep" / "main.bicep").read_text()
    container = bicep.split("name: 'aca-hosted-agent'", 1)[1].split("\n      ]\n      scale:", 1)[0]
    assert "image: CONTAINER_IMAGE" in container
    assert not re.search(r"(?m)^\s*command\s*:", container)
    monkeypatch.delenv("APPLICATIONINSIGHTS_CONNECTION_STRING", raising=False)
    monkeypatch.setattr(foundry_app, "build_foundry_model", lambda: mock_llm)
    host = Mock()
    create_host = Mock(return_value=host)
    monkeypatch.setattr(hosted_server, "create_host", create_host)
    hosted_server.main(["--protocol", "responses", "--config", str(ROOT / "langgraph.json"),
                        "--host", "127.0.0.1", "--port", "9012"])
    assert isinstance(create_host.call_args.args[0], CompiledStateGraph)
    host.run.assert_called_once_with(host="127.0.0.1", port=9012)


@pytest.mark.parametrize("connection_string", [None, "InstrumentationKey=00000000-0000-0000-0000-000000000000"])
def test_create_graph_tracing_is_opt_in_without_content(monkeypatch, mock_llm, connection_string):
    import azure.monitor.opentelemetry as azure_monitor

    tracing = Mock()
    exporter = Mock()
    monkeypatch.setattr(foundry_app, "enable_auto_tracing", tracing)
    monkeypatch.setattr(azure_monitor, "configure_azure_monitor", exporter)
    monkeypatch.setattr(foundry_app, "build_foundry_model", lambda: mock_llm)
    for key in ("AZURE_TRACING_GEN_AI_CONTENT_RECORDING_ENABLED", "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"):
        monkeypatch.setenv(key, "false")
    if connection_string is None:
        monkeypatch.delenv("APPLICATIONINSIGHTS_CONNECTION_STRING", raising=False)
    else:
        monkeypatch.setenv("APPLICATIONINSIGHTS_CONNECTION_STRING", connection_string)

    foundry_app.create_graph()

    if connection_string is None:
        tracing.assert_not_called()
    else:
        tracing.assert_called_once()
        tracer = tracing.call_args.kwargs["tracer"]
        assert isinstance(tracer, foundry_app.SafeErrorTracer)
        assert tracer._content_recording is False
    exporter.assert_not_called()
    assert os.environ["AZURE_TRACING_GEN_AI_CONTENT_RECORDING_ENABLED"] == "false"
    assert os.environ["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] == "false"


def test_deployed_hosts_disable_content_recording():
    agent = yaml.safe_load((ROOT / "agent.yaml").read_text())
    service = yaml.safe_load((ROOT / "azure.yaml").read_text())["services"]["claims-foundry-agent"]
    assert service["$ref"] == "./agent.yaml"
    assert "env" not in agent
    env = service["env"]
    assert env["PYTHONNOUSERSITE"] == "1"
    bicep = (ROOT / "infra" / "bicep" / "main.bicep").read_text()
    dockerfile = (ROOT / "deployment" / "aca-hosted" / "Dockerfile").read_text()
    for key in ("AZURE_TRACING_GEN_AI_CONTENT_RECORDING_ENABLED", "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"):
        assert env[key] == "false"
        assert f"name: '{key}'\n              value: 'false'" in bicep
        assert f"{key}=false" in dockerfile
    assert "APPLICATIONINSIGHTS_AUTH_MODE" not in env


def test_host_initialization_disables_content_even_if_previously_enabled():
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT / "src")
    env["AZURE_TRACING_GEN_AI_CONTENT_RECORDING_ENABLED"] = "true"
    env["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] = "true"
    code = (
        "import os, aca_hosted.app; "
        "assert os.environ['AZURE_TRACING_GEN_AI_CONTENT_RECORDING_ENABLED'] == 'false'; "
        "assert os.environ['OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT'] == 'false'"
    )
    subprocess.run([sys.executable, "-c", code], env=env, cwd=ROOT, check=True, timeout=60)


def test_model_exception_text_is_redacted_from_tracing(monkeypatch):
    from langchain_core.messages import HumanMessage
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )

    from claims_agent.graph import build_graph

    marker = "CLAIM-PRIVATE-TRACE-MARKER"
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = foundry_app.SafeErrorTracer(
        enable_content_recording=False, auto_configure_azure_monitor=False
    )
    tracer._tracer = provider.get_tracer("test")

    def handler(request):
        return httpx.Response(400, json={"error": {"code": "invalid_request", "message": marker}})

    model = ChatOpenAI(model="test", api_key="test", max_retries=0,
                       http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    graph = build_graph(model=model, sanitize_errors=True)
    with pytest.raises(RuntimeError, match="Model invocation failed"):
        graph.invoke({"messages": [HumanMessage(content="question")]}, config={"callbacks": [tracer]})
    spans = exporter.get_finished_spans()
    model_spans = [span for span in spans if span.name.startswith("chat ")]
    assert model_spans, [span.name for span in spans]
    assert any(span.status.description for span in model_spans)
    assert all(marker not in str(span.status.description) for span in spans)
    assert all(marker not in str(span.attributes) for span in spans)


def test_responses_host_does_not_log_model_exception_text(monkeypatch, caplog):
    from azure.ai.agentserver.responses.hosting import ResponsesAgentServerHost
    from azure.ai.agentserver.responses.store._memory import InMemoryResponseProvider
    from fastapi.testclient import TestClient
    from langchain_azure_ai.agents.hosting import ResponsesHostServer

    from tests.test_graph import RespondingModel

    marker = "CLAIM-PRIVATE-LOG-MARKER"
    monkeypatch.delenv("APPLICATIONINSIGHTS_CONNECTION_STRING", raising=False)
    monkeypatch.setattr(foundry_app, "build_foundry_model", lambda: RespondingModel(ValueError(marker)))
    app = ResponsesAgentServerHost(store=InMemoryResponseProvider(), configure_observability=None)
    host = ResponsesHostServer(foundry_app.create_graph(), app=app)
    with caplog.at_level("ERROR"), TestClient(host.app) as client:
        response = client.post("/responses", json={"input": "question", "store": False})
    assert response.status_code == 200
    assert response.json()["error"]
    assert "LangGraph response handler failed" in caplog.text
    assert marker not in caplog.text
    assert marker not in response.text


def test_host_default_observability_redacts_model_error(monkeypatch):
    # OTel providers and instrumentors are process-global, so exercise the real
    # host setup in a fresh interpreter rather than replacing its observability.
    if not os.environ.get("_CLAIMS_OBSERVABILITY_TEST"):
        env = os.environ.copy()
        env["_CLAIMS_OBSERVABILITY_TEST"] = "1"
        env["PYTHONPATH"] = str(ROOT / "src")
        result = subprocess.run(
            [sys.executable, "-m", "pytest", str(Path(__file__)),
             "-k", "test_host_default_observability_redacts_model_error",
             "-q", "-p", "no:cacheprovider"],
            check=False, cwd=ROOT, env=env, capture_output=True, text=True, timeout=120,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        return

    from azure.ai.agentserver.responses.store._memory import InMemoryResponseProvider
    from fastapi.testclient import TestClient
    from microsoft.opentelemetry._genai._langchain import LangChainInstrumentor
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )

    marker = "CLAIM-PRIVATE-DEFAULT-HOST-TRACE"
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    trace.set_tracer_provider(provider)

    def handler(request):
        return httpx.Response(400, json={"error": {"code": "invalid_request", "message": marker}})

    model = ChatOpenAI(model="test", api_key="test", max_retries=0, disable_streaming=True,
                       http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    monkeypatch.setenv("APPLICATIONINSIGHTS_CONNECTION_STRING", "present")
    monkeypatch.setattr(foundry_app, "build_foundry_model", lambda: model)
    graph = foundry_app.create_graph()
    # Avoid real Azure export while retaining the host's default setup.
    monkeypatch.delenv("APPLICATIONINSIGHTS_CONNECTION_STRING")
    host = hosted_server.create_host(graph, store=InMemoryResponseProvider())
    assert not LangChainInstrumentor().is_instrumented_by_opentelemetry
    with TestClient(host.app) as client:
        response = client.post("/responses", json={"input": "question", "store": False})
    assert response.status_code == 200
    spans = exporter.get_finished_spans()
    assert any(span.name.startswith("chat ") for span in spans), [span.name for span in spans]
    assert any(span.status.description for span in spans)
    for span in spans:
        assert marker not in str(span.status)
        assert marker not in str(span.status.description)
        assert marker not in str(span.attributes)
        assert marker not in str([(event.name, event.attributes) for event in span.events])


def test_responses_host_does_not_log_tool_exception_text(monkeypatch, caplog):
    from azure.ai.agentserver.responses.hosting import ResponsesAgentServerHost
    from azure.ai.agentserver.responses.store._memory import InMemoryResponseProvider
    from fastapi.testclient import TestClient
    from langchain_azure_ai.agents.hosting import ResponsesHostServer
    from langchain_core.messages import AIMessage
    from langchain_core.tools import tool

    import claims_agent.graph as graph_module

    marker = "CLAIM-PRIVATE-TOOL-LOG"

    @tool
    def failing_claim_tool(claim_id: str) -> str:
        """Look up a claim."""
        raise ValueError(f"{marker}: claim processing failed")

    class ToolCallingModel:
        def bind_tools(self, tools):
            return self

        def invoke(self, messages):
            return AIMessage(content="", tool_calls=[
                {"name": "failing_claim_tool", "args": {"claim_id": "123"}, "id": "call-1"}
            ])

    monkeypatch.delenv("APPLICATIONINSIGHTS_CONNECTION_STRING", raising=False)
    monkeypatch.setattr(graph_module, "CLAIMS_TOOLS", [failing_claim_tool])
    monkeypatch.setattr(foundry_app, "build_foundry_model", lambda: ToolCallingModel())
    app = ResponsesAgentServerHost(store=InMemoryResponseProvider(), configure_observability=None)
    host = ResponsesHostServer(foundry_app.create_graph(), app=app)
    with caplog.at_level(logging.DEBUG), TestClient(host.app) as client:
        response = client.post("/responses", json={"input": "question", "store": False})
    assert response.status_code == 200, response.text
    assert response.json()["error"]
    assert "LangGraph response handler failed" in caplog.text
    assert marker not in caplog.text
    assert marker not in response.text


def test_responses_endpoint_returns_content_filter_refusal(monkeypatch):
    from azure.ai.agentserver.responses.hosting import ResponsesAgentServerHost
    from azure.ai.agentserver.responses.store._memory import InMemoryResponseProvider
    from fastapi.testclient import TestClient
    from langchain_azure_ai.agents.hosting import ResponsesHostServer

    from claims_agent.graph import build_graph
    from tests.test_graph import REFUSAL, RespondingModel, bad_request

    monkeypatch.delenv("FOUNDRY_HOSTING_ENVIRONMENT", raising=False)
    app = ResponsesAgentServerHost(store=InMemoryResponseProvider(), configure_observability=None)
    graph = build_graph(model=RespondingModel(bad_request("content_filter")))
    host = ResponsesHostServer(graph, app=app)
    with TestClient(host.app) as client:
        response = client.post("/responses", json={"model": "claims", "input": "question", "store": False})
    assert response.status_code == 200, response.text
    assert REFUSAL in response.text


def test_responses_host_replays_previous_turn_without_graph_checkpointer(monkeypatch):
    from azure.ai.agentserver.responses.hosting import ResponsesAgentServerHost
    from azure.ai.agentserver.responses.store._memory import InMemoryResponseProvider
    from fastapi.testclient import TestClient
    from langchain_azure_ai.agents.hosting import ResponsesHostServer
    from langchain_core.messages import AIMessage, HumanMessage

    from claims_agent.graph import build_graph

    class HistoryModel:
        def __init__(self):
            self.turns = []

        def bind_tools(self, tools):
            return self

        def invoke(self, messages):
            self.turns.append([m.content for m in messages if isinstance(m, HumanMessage)])
            return AIMessage(content=f"answer {len(self.turns)}")

    monkeypatch.delenv("FOUNDRY_HOSTING_ENVIRONMENT", raising=False)
    model = HistoryModel()
    graph = build_graph(model=model)
    assert graph.checkpointer is None
    app = ResponsesAgentServerHost(store=InMemoryResponseProvider(), configure_observability=None)
    host = ResponsesHostServer(graph, app=app)
    with TestClient(host.app) as client:
        first = client.post("/responses", json={"model": "claims", "input": "first", "store": True})
        assert first.status_code == 200, first.text
        second = client.post("/responses", json={
            "model": "claims", "input": "second", "previous_response_id": first.json()["id"], "store": True,
        })
    assert second.status_code == 200, second.text
    assert "answer 2" in second.text
    assert model.turns == [["first"], ["first", "second"]]


def _build_azure_openai_model(monkeypatch, **env):
    captured = {}
    credential = object()

    class DummyModel:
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
    monkeypatch.setattr(foundry_app, "build_credential", lambda: credential)
    monkeypatch.setattr(foundry_app, "AzureChatOpenAI", DummyModel)
    monkeypatch.setattr(
        foundry_app,
        "get_bearer_token_provider",
        lambda value, scope: lambda: f"token::{scope}" if value is credential else "unexpected",
    )
    assert isinstance(foundry_app.build_foundry_model(), DummyModel)
    return captured


def test_build_foundry_model_uses_azure_endpoint_and_token_provider(monkeypatch):
    kwargs = _build_azure_openai_model(
        monkeypatch, FOUNDRY_PROJECT_ENDPOINT="https://project.example.test/api/projects/my-project"
    )
    assert kwargs["azure_endpoint"] == "https://project.example.test"
    assert kwargs["azure_deployment"] == "gpt-4.1-mini"
    assert kwargs["api_version"] == "2024-10-21"
    assert kwargs["azure_ad_token_provider"]() == "token::https://cognitiveservices.azure.com/.default"


def test_foundry_audience_override_does_not_change_azure_openai_audience(monkeypatch):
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
        AZURE_AI_TOKEN_AUDIENCE="https://custom-ai.example/.default",
    )
    assert kwargs["azure_ad_token_provider"]() == "token::https://custom-aoai.example/.default"
    assert kwargs["disable_streaming"] is True
    assert kwargs["tags"] == [TAG_NOSTREAM]


def test_build_foundry_model_uses_project_openai_v1_endpoint_when_foundry_hosted(monkeypatch):
    captured = {}
    monkeypatch.setenv("FOUNDRY_HOSTING_ENVIRONMENT", "1")
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "https://acct.services.ai.azure.com/api/projects/my-project/")
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://account.example.test")
    monkeypatch.delenv("AZURE_AI_TOKEN_AUDIENCE", raising=False)
    monkeypatch.setattr(foundry_app, "build_credential", lambda: object())
    monkeypatch.setattr(foundry_app, "get_bearer_token_provider", lambda credential, scope: lambda: scope)
    monkeypatch.setattr(foundry_app, "ChatOpenAI", lambda **kwargs: captured.update(kwargs))
    foundry_app.build_foundry_model()
    assert captured["base_url"] == "https://acct.services.ai.azure.com/api/projects/my-project/openai/v1"
    assert captured["api_key"]() == "https://ai.azure.com/.default"
    assert captured["store"] is False
    assert captured["disable_streaming"] is True
    assert captured["tags"] == [TAG_NOSTREAM]
    monkeypatch.setenv("AZURE_AI_TOKEN_AUDIENCE", "https://custom-ai.example/.default")
    monkeypatch.setenv("AZURE_OPENAI_TOKEN_AUDIENCE", "https://custom-aoai.example/.default")
    foundry_app.build_foundry_model()
    assert captured["api_key"]() == "https://custom-ai.example/.default"


@pytest.mark.parametrize("foundry", [False, True])
@pytest.mark.parametrize("stream", [False, True])
def test_filtered_completion_never_streams_partial_text(monkeypatch, foundry, stream):
    from azure.ai.agentserver.responses.hosting import ResponsesAgentServerHost
    from azure.ai.agentserver.responses.store._memory import InMemoryResponseProvider
    from fastapi.testclient import TestClient
    from langchain_azure_ai.agents.hosting import ResponsesHostServer

    from tests.test_graph import REFUSAL

    marker = "FILTERED-PARTIAL-TEXT"
    requests = []

    def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        if body.get("stream"):
            chunks = [
                {"id": "chatcmpl-1", "object": "chat.completion.chunk", "created": 0, "model": "test",
                 "choices": [{"index": 0, "delta": {"role": "assistant", "content": marker}, "finish_reason": None}]},
                {"id": "chatcmpl-1", "object": "chat.completion.chunk", "created": 0, "model": "test",
                 "choices": [{"index": 0, "delta": {}, "finish_reason": "content_filter"}]},
            ]
            return httpx.Response(200, text="".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + "data: [DONE]\n\n",
                                  headers={"content-type": "text/event-stream"})
        return httpx.Response(200, json={
            "id": "chatcmpl-1", "object": "chat.completion", "created": 0, "model": "test",
            "choices": [{"index": 0, "finish_reason": "content_filter",
                         "message": {"role": "assistant", "content": marker}}],
        })

    transport = httpx.MockTransport(handler)
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "https://acct.example/api/projects/project")
    monkeypatch.delenv("APPLICATIONINSIGHTS_CONNECTION_STRING", raising=False)
    monkeypatch.delenv("AZURE_OPENAI_ENDPOINT", raising=False)
    if foundry:
        monkeypatch.setenv("FOUNDRY_HOSTING_ENVIRONMENT", "1")
    else:
        monkeypatch.delenv("FOUNDRY_HOSTING_ENVIRONMENT", raising=False)
    monkeypatch.setattr(foundry_app, "build_credential", lambda: object())
    monkeypatch.setattr(foundry_app, "get_bearer_token_provider", lambda credential, scope: lambda: "token")
    for name, cls in (("ChatOpenAI", ChatOpenAI), ("AzureChatOpenAI", AzureChatOpenAI)):
        monkeypatch.setattr(foundry_app, name, lambda cls=cls, **kwargs: cls(
            **kwargs, http_client=httpx.Client(transport=transport),
            http_async_client=httpx.AsyncClient(transport=transport),
        ))
    app = ResponsesAgentServerHost(store=InMemoryResponseProvider(), configure_observability=None)
    host = ResponsesHostServer(foundry_app.create_graph(), app=app)
    with TestClient(host.app) as client:
        response = client.post("/responses", json={"input": "question", "store": False, "stream": stream})
    assert response.status_code == 200, response.text
    assert marker not in response.text
    assert REFUSAL in response.text
    assert requests and not any(request.get("stream", False) for request in requests)


def test_foundry_hosted_model_sends_fresh_bearer_tokens_sync_and_async(monkeypatch):
    requests = []
    token_threads = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={
            "id": "chatcmpl-1", "object": "chat.completion", "created": 0, "model": "gpt-4.1",
            "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "ok"}}],
        })

    def token():
        token_threads.append(threading.current_thread())
        return f"token-{len(token_threads)}"

    transport = httpx.MockTransport(handler)
    monkeypatch.setenv("FOUNDRY_HOSTING_ENVIRONMENT", "1")
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "https://acct.example/api/projects/project")
    monkeypatch.delenv("AZURE_OPENAI_ENDPOINT", raising=False)
    monkeypatch.setattr(foundry_app, "build_credential", lambda: object())
    monkeypatch.setattr(foundry_app, "get_bearer_token_provider", lambda credential, scope: token)
    monkeypatch.setattr(
        foundry_app, "ChatOpenAI",
        lambda **kwargs: ChatOpenAI(
            **kwargs, http_client=httpx.Client(transport=transport),
            http_async_client=httpx.AsyncClient(transport=transport),
        ),
    )
    model = foundry_app.build_foundry_model()
    assert model.invoke("hi").content == "ok"
    assert asyncio.run(model.ainvoke("hi")).content == "ok"
    assert requests[0].headers["Authorization"] == "Bearer token-1"
    assert requests[1].headers["Authorization"] == "Bearer token-2"
    assert token_threads[-1] is not threading.main_thread()


def _stub_azd_path(tmp_path: Path) -> str:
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
