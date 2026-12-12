import aca_hosted.app as foundry_app


def test_build_foundry_model_uses_azure_endpoint_and_token_provider(monkeypatch) -> None:
    captured = {}

    sentinel_credential = object()

    monkeypatch.delenv("FOUNDRY_HOSTING_ENVIRONMENT", raising=False)
    monkeypatch.delenv("AZURE_OPENAI_ENDPOINT", raising=False)
    monkeypatch.delenv("AZURE_AI_TOKEN_AUDIENCE", raising=False)
    monkeypatch.delenv("AZURE_AI_API_VERSION", raising=False)
    monkeypatch.delenv("FOUNDRY_PROJECT_NAME", raising=False)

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


def test_build_foundry_model_uses_project_openai_v1_endpoint_when_foundry_hosted(monkeypatch) -> None:
    import httpx
    from langchain_openai import ChatOpenAI

    tokens = iter(["token-1", "token-2"])
    scopes = []
    requests = []

    def token_provider_factory(credential, scope):
        scopes.append(scope)
        return lambda: next(tokens)

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-1",
                "object": "chat.completion",
                "created": 0,
                "model": "gpt-4.1-mini",
                "choices": [
                    {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "ok"}}
                ],
            },
        )

    monkeypatch.delenv("AZURE_OPENAI_ENDPOINT", raising=False)
    monkeypatch.delenv("FOUNDRY_PROJECT_NAME", raising=False)
    monkeypatch.delenv("AZURE_AI_TOKEN_AUDIENCE", raising=False)
    monkeypatch.setenv("FOUNDRY_HOSTING_ENVIRONMENT", "1")
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "https://acct.services.ai.azure.com/api/projects/my-project/")
    monkeypatch.setenv("AZURE_AI_MODEL_DEPLOYMENT_NAME", "gpt-4.1-mini")
    monkeypatch.setattr(foundry_app, "build_credential", lambda: object())
    monkeypatch.setattr(foundry_app, "get_bearer_token_provider", token_provider_factory)

    model = foundry_app.build_foundry_model()
    assert isinstance(model, ChatOpenAI)
    model.http_client._transport = httpx.MockTransport(handler)

    assert model.invoke("hi").content == "ok"
    model.invoke("again")

    assert scopes == ["https://ai.azure.com/.default"]
    assert str(requests[0].url) == "https://acct.services.ai.azure.com/api/projects/my-project/openai/v1/chat/completions"
    assert requests[0].headers["Authorization"] == "Bearer token-1"
    assert requests[1].headers["Authorization"] == "Bearer token-2"
    assert b'"model":"gpt-4.1-mini"' in requests[0].content.replace(b" ", b"")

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
        foundry_app.LangGraphHostedAgent(FakeGraph()),
        history_source="agent",
        # Skip SDK console logging/OTel exporters, which outlive the test and write to closed streams.
        configure_observability=None,
    )
    response = TestClient(server).post("/responses", json={"input": "What is the status of claim CLM-1001?"})

    body = response.json()
    assert response.status_code == 200
    assert body.get("error") is None
    assert body["output"][0]["content"][0]["text"] == "echo: What is the status of claim CLM-1001?"

def test_hosted_agent_keeps_context_for_previous_response_id_follow_ups() -> None:
    from langchain_core.messages import AIMessage, HumanMessage
    from starlette.testclient import TestClient

    calls = []

    class RecordingGraph:
        def invoke(self, state, config):
            calls.append([(type(m).__name__, m.content) for m in state["messages"]])
            return {"messages": [*state["messages"], AIMessage(content=f"answer {len(calls)}")]}

    server = foundry_app.ResponsesHostServer(
        foundry_app.LangGraphHostedAgent(RecordingGraph()),
        history_source="agent",
        configure_observability=None,
    )
    client = TestClient(server)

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
