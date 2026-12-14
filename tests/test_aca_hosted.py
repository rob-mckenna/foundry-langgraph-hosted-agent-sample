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
from langchain_openai import ChatOpenAI

import aca_hosted.app as foundry_app

ROOT = Path(__file__).resolve().parents[1]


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
    )
    assert kwargs["azure_ad_token_provider"]() == "token::https://custom-aoai.example/.default"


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
