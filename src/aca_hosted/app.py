import os

from azure.identity import get_bearer_token_provider
from dotenv import load_dotenv
from langchain_azure_ai.callbacks.tracers import enable_auto_tracing
from langchain_core.language_models import BaseChatModel
from langchain_openai import AzureChatOpenAI, ChatOpenAI
from langgraph.constants import TAG_NOSTREAM

from aca_hosted.tracing import SafeErrorTracer
from claims_agent.azure_auth import build_credential
from claims_agent.graph import build_graph

load_dotenv()

os.environ["AZURE_TRACING_GEN_AI_CONTENT_RECORDING_ENABLED"] = "false"
os.environ["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] = "false"

_FOUNDRY_PROJECT_AUDIENCE = "https://ai.azure.com/.default"
_AZURE_OPENAI_AUDIENCE = "https://cognitiveservices.azure.com/.default"


def build_foundry_model() -> BaseChatModel:
    is_foundry_hosted = os.environ.get("FOUNDRY_HOSTING_ENVIRONMENT") == "1"
    if is_foundry_hosted:
        raw_endpoint = os.environ.get("FOUNDRY_PROJECT_ENDPOINT", "")
    else:
        raw_endpoint = os.environ.get(
            "AZURE_OPENAI_ENDPOINT", os.environ.get("FOUNDRY_PROJECT_ENDPOINT", "")
        )
    raw_endpoint = raw_endpoint.rstrip("/")
    base_endpoint = raw_endpoint.split("/api/projects")[0]
    deployment = os.environ.get("AZURE_AI_MODEL_DEPLOYMENT_NAME", "gpt-4.1")
    credential = build_credential()

    if is_foundry_hosted:
        project_name = os.environ.get("FOUNDRY_PROJECT_NAME")
        if "/api/projects" not in raw_endpoint and project_name:
            raw_endpoint = f"{base_endpoint}/api/projects/{project_name}"
        audience = os.environ.get("AZURE_AI_TOKEN_AUDIENCE", _FOUNDRY_PROJECT_AUDIENCE)
        return ChatOpenAI(
            model=deployment,
            base_url=f"{raw_endpoint}/openai/v1",
            api_key=get_bearer_token_provider(credential, audience),
            store=False,
            disable_streaming=True,
            tags=[TAG_NOSTREAM],
        )

    audience = os.environ.get("AZURE_OPENAI_TOKEN_AUDIENCE", _AZURE_OPENAI_AUDIENCE)
    return AzureChatOpenAI(
        azure_endpoint=base_endpoint,
        azure_deployment=deployment,
        api_version=os.environ.get("AZURE_AI_API_VERSION", "2024-10-21"),
        azure_ad_token_provider=get_bearer_token_provider(credential, audience),
        disable_streaming=True,
        tags=[TAG_NOSTREAM],
    )


def create_graph():
    if os.environ.get("APPLICATIONINSIGHTS_CONNECTION_STRING"):
        enable_auto_tracing(tracer=SafeErrorTracer(
            enable_content_recording=False, auto_configure_azure_monitor=False
        ))
    return build_graph(model=build_foundry_model(), sanitize_errors=True)
