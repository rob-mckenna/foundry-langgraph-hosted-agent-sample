# LangGraph to Microsoft Foundry Migration Checklist

This repository demonstrates three hosts for one shared claims agent:

- **Standalone:** `src/standalone_api/app.py` exposes FastAPI `/chat` and `/chat/history`.
- **ACA-hosted:** the official Responses host exposes the protocol on port `8088`, with `aca_hosted.server` loading `src/aca_hosted/app.py:create_graph` through `langgraph.json`.
- **Foundry-hosted:** the same ACA host image is deployed as a Foundry hosted agent.

The graph, tools, prompts, and state definitions live under `src/claims_agent/` and are shared across the modes. The migration changes the host and model configuration, not the graph topology.

## What changes when moving to Foundry

1. **Keep the shared agent core.** Continue to build the graph with `claims_agent.graph.build_graph`; the tools and prompts remain shared.
2. **Use configuration-driven hosting.** `langgraph.json` selects `src/aca_hosted/app.py:create_graph`, and `aca_hosted.server` configures the official Responses host without a custom adapter.
3. **Configure model access.** Standalone uses `AZURE_OPENAI_ENDPOINT` and `AZURE_OPENAI_DEPLOYMENT`. The ACA/Foundry host uses `AZURE_AI_MODEL_DEPLOYMENT_NAME` and an Azure endpoint supplied through `AZURE_OPENAI_ENDPOINT` or `FOUNDRY_PROJECT_ENDPOINT`. The app strips `/api/projects/...` for ACA account-level access and reconstructs the project path when `FOUNDRY_PROJECT_NAME` is supplied with a base endpoint. `AZURE_AI_API_VERSION` defaults to `2024-10-21`.
4. **Use the Foundry definition and image.** The root `azure.yaml` references the hosted-agent definition in `agent.yaml` and configures its runtime environment; `deployment/aca-hosted/Dockerfile` is shared by the ACA and Foundry modes.
5. **Deploy from the repository root.** The root `azure.yaml` is canonical. `azd up` provisions `infra/bicep` and deploys the standalone Container App, ACA-hosted Container App, and Foundry hosted agent.

## Runtime and state notes

The ACA-hosted endpoint has no application-level caller authentication; secure its ingress or place it behind an authenticated gateway. Foundry handles caller authentication at the platform boundary. The app obtains Azure credentials through `DefaultAzureCredential`, using managed identity in Azure and developer credentials locally.

The standalone host uses process-local LangGraph `MemorySaver`, keyed by `thread_id`; it does not survive process restarts. The Responses hosts manage history without a graph checkpointer. ACA defaults to a replica-local file store without a persistent volume, so it is not durable across restarts or scale-out; Foundry manages its hosted response history.

## Quick local setup

Install dependencies, authenticate with Azure, and set `PYTHONPATH=src`. Run standalone with:

```bash
python -m uvicorn standalone_api.app:app --app-dir src --host 0.0.0.0 --port 8080
```

Run the ACA/Foundry host locally with:

```bash
PORT=8088 AZURE_TRACING_GEN_AI_CONTENT_RECORDING_ENABLED=false \
  OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=false \
  python -m aca_hosted.server --protocol responses
```

Set `USE_MANAGED_IDENTITY=false` for local development. Configure `FOUNDRY_PROJECT_ENDPOINT` and `AZURE_AI_MODEL_DEPLOYMENT_NAME` for the ACA/Foundry host; Azure deployments configure the managed identity and endpoint through the Bicep template and Foundry runtime.

## Dependencies

The relevant hosting dependencies are declared in `requirements.txt`: `langchain-azure-ai[hosting,opentelemetry]`, `azure-ai-projects`, and `azure-identity`, alongside LangGraph and LangChain. Direct packages are pinned to tested versions; the hosting extra resolves the protocol SDKs. Upgrade together and re-run the tests.

## Customer checklist

- Keep the graph, tools, prompts, and state in the shared agent package.
- Add `langgraph.json` with the zero-argument compiled graph factory.
- Start `aca_hosted.server` with `--protocol responses`.
- Configure model endpoint, deployment, and managed identity for the target host.
- Package the host in the ACA image and declare the agent in the root `agent.yaml`.
- Deploy through root `azure.yaml`; validate that any external ACA ingress is protected appropriately.
- Choose a durable checkpointer if conversation state must survive process restarts.

## Official Microsoft references

- [Use LangGraph with the Agent Service](https://learn.microsoft.com/en-us/azure/foundry/how-to/develop/langchain-agents)
- [Host LangGraph agents as Foundry hosted agents](https://learn.microsoft.com/en-us/azure/foundry/how-to/develop/langchain-hosted-agents)
- [Foundry samples: LangGraph hosted agents](https://github.com/microsoft-foundry/foundry-samples/tree/main/samples/python/hosted-agents/langgraph)
- [Video: Host your agents on Foundry — LangChain + LangGraph](https://www.youtube.com/watch?v=mFZHq5mTt0A)
