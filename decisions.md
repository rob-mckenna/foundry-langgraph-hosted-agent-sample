# Squad Decisions

## Active Decisions

### Holtzmann Architecture Decision (2026-06-05)

**Status:** Approved

Design a simple demo that shows one claims status inquiry agent implemented once in LangGraph, then exposed in three hosting modes:
1. standalone FastAPI on Azure Container Apps
2. Agent Framework Responses host on Azure Container Apps
3. Microsoft Foundry hosted agent service

**Key decisions:**
1. Keep one shared agent package (`src\claims_agent\`)
2. Separate hosting adapters from business logic (`src\standalone_api\app.py`, `src\aca_hosted\app.py`)
3. Use simple, deterministic payor tools (claim status, eligibility, benefits)
4. Use one graph factory for both variants
5. Keep prompts and domain language in shared files
6. Use the root `azure.yaml` and `infra\bicep` as the deployment source of truth; share the ACA-hosted image with Foundry
7. Optimize the demo for side-by-side diff (show what stays the same vs. what changes)

**Proposed structure:** Single shared agent core + thin runtime adapters for standalone and Foundry hosting.

### Gozer Frontend Decision (2026-06-13)

**Status:** Approved

Keep the demo UI in a new self-contained `frontend/` folder with no build tooling or external dependencies.

**Rationale:** This keeps the sample easy to open, easy to demo, and aligned with the project's lightweight hosted-agent story. The standalone FastAPI `/chat` endpoint now allows cross-origin requests so the static frontend can call `http://localhost:8080/chat` from either `file://` or a local static server.

### Holtzmann Demo Polish (2026-06-13)

**Status:** Approved

Standardize the demo narrative on standalone at port `8080` with `/chat`, and ACA/Foundry at port `8088` with `/responses`. Describe the shared host exactly as implemented: `LangGraphHostedAgent` adapts the shared graph and `ResponsesHostServer(agent)` exposes it. The model endpoint and deployment configuration vary by hosting mode.

**Rationale:** The deployment and documentation source of truth is the repository-root `azure.yaml`; the host implementation is `src\aca_hosted\app.py`. LangGraph `MemorySaver` state is in-memory and not durable across restarts. Keeping docs aligned with these facts preserves the portability story.

### Patty Capabilities Decision (2026-06-13)

**Status:** Approved

The standalone chat history endpoint returns only user and assistant messages from a thread, excluding tool-call and tool-result entries.

**Rationale:** Frontend history consumers need a stable conversational transcript, while LangGraph tool traffic remains implementation detail that would add noise to the UI.

### Patty CI/CD Decision (2026-06-13)

**Status:** Approved

Use one focused workflow on `ubuntu-latest` for pushes and pull requests to `main`, installing from `requirements.txt`, linting with Ruff, and running pytest with `PYTHONPATH=src`.

**Rationale:** This keeps the backend validation path small, fast, and aligned with the existing project layout and dependency source of truth.

### Patty Deployment Decision (2026-06-13)

**Status:** Approved

Use Azure Container Apps as the shared deployment target for both hosting models, and prefer managed identities over embedded secrets.

- Standalone deployment uses a Container App with the FastAPI host on port 8080.
- Foundry deployment provisions a user-assigned managed identity in Bicep, grants Azure OpenAI access through RBAC, and uses that identity for ACR pulls when a registry resource ID is provided.
- Deployment scripts are responsible for wiring the required host-specific environment variables instead of duplicating runtime logic.

## Governance

- All meaningful changes require team consensus
- Document architectural decisions here
- Keep history focused on work, decisions focused on direction


### 2026-12-04T15:31:29-05:00: Delete merged PR branches

**By:** Rob McKenna (via Copilot)

**What:** Delete branches associated with PRs once the PR is merged (both remote and local). GitHub repo setting `delete_branch_on_merge` is enabled to automate remote deletion.

**Why:** User request — captured for team memory


### 2026-11-30T05:52:25.484-05:00: App Insights connection auth

**By:** Holtzmann

**What:** YES (high confidence in documented support). Update the existing `AppInsights` project connection to `ProjectManagedIdentity`, use the Application Insights resource ID as `target`, put the full connection string in `metadata.ApplicationInsightsConnectionString`, keep `metadata.ResourceId`, and remove `credentials`. Keep the connection name, azd outputs, and environment variable names unchanged. This is a recommendation, not an infrastructure change; the pinned `2025-06-01` deployment was not tested.

**Why:** Microsoft Learn explicitly documents this Bicep/ARM/REST configuration for Foundry trace ingestion and restricts this category to `ProjectManagedIdentity` or `ApiKey` with the full connection string as the key. An auth type listed in the generic ARM schema does not establish support for this category. Assign **Monitoring Metrics Publisher** (`3913510d-42f4-4e42-8a64-420c390055eb`) at `applicationInsights.id` to `foundryProject.identity.principalId` (Foundry server-side traces), and separately to the hosted Agent Identity's Entra object ID for traces emitted by hosted agent code. Set `DisableLocalAuth: true` on the Application Insights component to enforce Entra-only ingestion once senders are ready. This does not change ACA's Log Analytics shared key or the AI Services account's local-auth setting.

The current connection-string target and bare instrumentation-key credential do not match Azure-Samples' azd template: if retaining `ApiKey`, use the App Insights resource ID as `target` and the full connection string as `credentials.key`. The Foundry samples App Insights example also uses that pairing.

**Sources:**
- [Foundry trace ingestion with Entra authentication](https://learn.microsoft.com/en-us/azure/foundry/observability/how-to/trace-ingestion-entra-authentication)
- [ARM/Bicep reference, 2025-06-01](https://learn.microsoft.com/en-us/azure/templates/microsoft.cognitiveservices/2025-06-01/accounts/projects/connections)
- [Monitoring Metrics Publisher role](https://learn.microsoft.com/en-us/azure/role-based-access-control/built-in-roles/monitor#monitoring-metrics-publisher)
- [Azure-Samples azd starter App Insights connection](https://github.com/Azure-Samples/azd-ai-starter-basic/blob/main/infra/core/ai/ai-project.bicep#L179-L195)
- [Foundry samples App Insights connection](https://github.com/azure-ai-foundry/foundry-samples/blob/main/infrastructure/infrastructure-setup-bicep/01-connections/connection-application-insights.bicep)


### 2026-11-30T02:27:07.763-05:00: Fork-safe manual deployment

**By:** Patty

**What:** Restrict the deployment workflow to manual dispatch and check the three OIDC secrets in the existing production-environment deploy job. The check emits a boolean step output; every subsequent deployment step runs only when that output is true. If any secret is missing, the check emits a notice and the deploy job succeeds with the remaining steps skipped.

**Why:** Forks without Azure credentials should not fail at Azure login, environment secrets are available only in the production job, and reusing that job avoids triggering environment protections twice. The CI job remains required and unchanged.
