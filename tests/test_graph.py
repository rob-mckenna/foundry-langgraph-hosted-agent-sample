import pytest
import httpx
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from openai import BadRequestError

import claims_agent.graph as graph_module
from claims_agent.graph import build_graph


REFUSAL = "I'm sorry, I can't help with that request. Please try a different question."


def bad_request(code):
    return BadRequestError(
        "request rejected",
        response=httpx.Response(400, request=httpx.Request("POST", "https://example.test")),
        body={"code": code},
    )


class RespondingModel:
    def __init__(self, response):
        self.response = response

    def bind_tools(self, tools):
        return self

    def invoke(self, messages):
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


@pytest.mark.parametrize("response", [
    bad_request("content_filter"),
    AIMessage(content="unsafe partial text", response_metadata={"finish_reason": "content_filter"}),
    ValueError("Azure has not provided the response due to a content filter being triggered"),
])
def test_content_filter_returns_clean_refusal(response):
    result = build_graph(model=RespondingModel(response)).invoke({"messages": [HumanMessage(content="question")]})
    assert result["messages"][-1].content == REFUSAL
    assert not result["messages"][-1].tool_calls


@pytest.mark.parametrize("error", [bad_request("invalid_request"), ValueError("other error")])
def test_unrelated_model_errors_are_reraised(error):
    with pytest.raises(type(error)) as caught:
        build_graph(model=RespondingModel(error)).invoke({"messages": [HumanMessage(content="question")]})
    assert caught.value is error


class DummyToolCallingModel:
    def bind_tools(self, tools):
        self.tools = tools
        return self

    def invoke(self, messages):
        last_message = messages[-1]
        if isinstance(last_message, HumanMessage):
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call-1",
                        "name": "lookup_claim_status",
                        "args": {"claim_id": "CLM-1001"},
                        "type": "tool_call",
                    }
                ],
            )
        if isinstance(last_message, ToolMessage):
            return AIMessage(content=f"Claim status response: {last_message.content}")
        raise AssertionError(f"Unexpected message type: {type(last_message)!r}")


def test_build_default_model_uses_default_azure_credential(monkeypatch) -> None:
    captured = {}

    sentinel_credential = object()

    class DummyAzureChatOpenAI:
        def __init__(self, **kwargs):
            captured["kwargs"] = kwargs

    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://example.openai.azure.com/")
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT", "gpt-4.1-mini")
    monkeypatch.setattr(graph_module, "build_credential", lambda: sentinel_credential)
    monkeypatch.setattr(graph_module, "AzureChatOpenAI", DummyAzureChatOpenAI)
    monkeypatch.setattr(
        graph_module,
        "get_bearer_token_provider",
        lambda credential, scope: f"token::{scope}::sentinel" if credential is sentinel_credential else "unexpected",
    )

    model = graph_module._build_default_model()

    assert isinstance(model, DummyAzureChatOpenAI)
    assert captured["kwargs"] == {
        "azure_deployment": "gpt-4.1-mini",
        "azure_endpoint": "https://example.openai.azure.com",
        "azure_ad_token_provider": "token::https://ai.azure.com/.default::sentinel",
        "api_version": "2024-12-01-preview",
    }


def test_build_default_model_requires_azure_openai_configuration(monkeypatch) -> None:
    monkeypatch.delenv("AZURE_OPENAI_ENDPOINT", raising=False)
    monkeypatch.delenv("AZURE_OPENAI_DEPLOYMENT", raising=False)

    with pytest.raises(RuntimeError, match="AZURE_OPENAI_ENDPOINT and AZURE_OPENAI_DEPLOYMENT"):
        graph_module._build_default_model()


def test_build_graph_executes_tool_loop() -> None:
    graph = build_graph(model=DummyToolCallingModel())
    result = graph.invoke({"messages": [HumanMessage(content="What is the status of claim CLM-1001?")]})
    final_message = result["messages"][-1]
    assert isinstance(final_message, AIMessage)
    assert "CLM-1001" in final_message.content
    assert "approved" in final_message.content


def test_build_graph_system_prompt_requires_full_claim_details() -> None:
    from langchain_core.messages import SystemMessage

    seen = []

    class CapturingModel(DummyToolCallingModel):
        def invoke(self, messages):
            seen.append(messages[0])
            return super().invoke(messages)

    build_graph(model=CapturingModel()).invoke({"messages": [HumanMessage(content="Status of CLM-1001?")]})

    assert isinstance(seen[0], SystemMessage)
    # "status" alone appears elsewhere in the prompt, so check the full instruction.
    assert "always state the claim status, provider, service date, and amount" in seen[0].content
