import aca_hosted.app as foundry_app


def test_build_foundry_model_uses_azure_endpoint_and_token_provider(monkeypatch) -> None:
    captured = {}

    sentinel_credential = object()

    class DummyAzureChatOpenAI:
        def __init__(self, **kwargs):
            captured["kwargs"] = kwargs

    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "https://project.example.test/api/projects/my-project")
    monkeypatch.setenv("AZURE_AI_MODEL_DEPLOYMENT_NAME", "gpt-4.1-mini")
    monkeypatch.setattr(foundry_app, "build_credential", lambda: sentinel_credential)
    monkeypatch.setattr(foundry_app, "AzureChatOpenAI", DummyAzureChatOpenAI)
    monkeypatch.setattr(
        foundry_app,
        "get_bearer_token_provider",
        lambda credential, scope: lambda: f"token::{scope}" if credential is sentinel_credential else "unexpected",
    )

    model = foundry_app.build_foundry_model()

    assert isinstance(model, DummyAzureChatOpenAI)
    assert captured["kwargs"]["azure_endpoint"] == "https://project.example.test"
    assert captured["kwargs"]["azure_deployment"] == "gpt-4.1-mini"
    assert captured["kwargs"]["api_version"] == "2024-10-21"
    # token_provider is a callable, check it's passed with cognitiveservices audience
    assert callable(captured["kwargs"]["azure_ad_token_provider"])
    assert captured["kwargs"]["azure_ad_token_provider"]() == "token::https://cognitiveservices.azure.com/.default"

def test_build_foundry_model_keeps_project_endpoint_when_foundry_hosted(monkeypatch) -> None:
    captured = {}

    class DummyAzureChatOpenAI:
        def __init__(self, **kwargs):
            captured["kwargs"] = kwargs

    monkeypatch.delenv("AZURE_OPENAI_ENDPOINT", raising=False)
    monkeypatch.delenv("FOUNDRY_PROJECT_NAME", raising=False)
    monkeypatch.delenv("AZURE_AI_TOKEN_AUDIENCE", raising=False)
    monkeypatch.setenv("FOUNDRY_HOSTING_ENVIRONMENT", "1")
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "https://acct.services.ai.azure.com/api/projects/my-project/")
    monkeypatch.setattr(foundry_app, "build_credential", lambda: object())
    monkeypatch.setattr(foundry_app, "AzureChatOpenAI", DummyAzureChatOpenAI)
    monkeypatch.setattr(foundry_app, "get_bearer_token_provider", lambda credential, scope: lambda: f"token::{scope}")

    foundry_app.build_foundry_model()

    assert captured["kwargs"]["azure_endpoint"] == "https://acct.services.ai.azure.com/api/projects/my-project"
    assert captured["kwargs"]["azure_ad_token_provider"]() == "token::https://ai.azure.com/.default"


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
    monkeypatch.setattr(foundry_app, "build_graph", lambda model=None, checkpointer=None: sentinel_graph if model is sentinel_model else None)
    monkeypatch.setattr(foundry_app, "ResponsesHostServer", DummyServer)
    monkeypatch.setenv("PORT", "9091")

    foundry_app.main()

    assert isinstance(captured["agent"], foundry_app.LangGraphHostedAgent)
    assert captured["kwargs"] == {"history_source": "agent"}
    assert captured["port"] == 9091


def test_hosted_agent_serves_responses_through_real_host_server() -> None:
    from langchain_core.messages import AIMessage
    from starlette.testclient import TestClient

    class FakeGraph:
        def invoke(self, state, config):
            return {"messages": [AIMessage(content=f"echo: {state['messages'][0].content}")]}

    server = foundry_app.ResponsesHostServer(
        foundry_app.LangGraphHostedAgent(FakeGraph()), history_source="agent"
    )
    response = TestClient(server).post("/responses", json={"input": "What is the status of claim CLM-1001?"})

    body = response.json()
    assert response.status_code == 200
    assert body.get("error") is None
    assert body["output"][0]["content"][0]["text"] == "echo: What is the status of claim CLM-1001?"
