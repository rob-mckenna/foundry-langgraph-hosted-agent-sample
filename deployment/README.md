# Deployment

The repository-root `azure.yaml` is the canonical azd deployment configuration. It deploys the standalone and ACA-hosted Container Apps plus the Foundry hosted agent. The standalone script below is an optional manual path for deploying only the standalone Container App.

## Prerequisites

- Azure CLI (`az`) logged in
- Access to the target Azure subscription and resource group
- Azure Developer CLI (`azd`) for the complete three-mode deployment, with the `azure.ai.agents` extension (`azd extension install azure.ai.agents` or `azd extension update azure.ai.agents`; version 1.3.1 or later). The azd path builds images remotely in Azure Container Registry, so Docker is not required for it.
- For the standalone script only: an existing Azure Container Registry (ACR). The script builds the image remotely with ACR Tasks, so Docker is not required for it either.

## Standalone Container App

The standalone host runs the FastAPI `/chat` surface from `deployment/standalone/Dockerfile` on port `8080`.

### Required runtime settings

```bash
export AZURE_OPENAI_ENDPOINT="https://<resource>.openai.azure.com"
export AZURE_OPENAI_DEPLOYMENT="gpt-4.1"
```

### Optional managed identity RBAC

If you want the script to grant the Container App identity access to Azure OpenAI automatically, also set:

```bash
export AZURE_OPENAI_RESOURCE_ID="/subscriptions/<sub>/resourceGroups/<rg>/providers/Microsoft.CognitiveServices/accounts/<name>"
```

### Deploy command

```bash
deployment/standalone/deploy.sh <resource-group> <acr-name> <app-name> [image-tag]
```

What the script does:

1. creates or reuses a Container Apps environment whose logs go to Log Analytics through an Azure Monitor diagnostic setting, without a workspace shared key
2. builds the standalone image from `deployment/standalone/Dockerfile` in your ACR with `az acr build` (ACR Tasks), so no local Docker is needed
3. creates or updates the Container App
4. injects `AZURE_OPENAI_ENDPOINT` and `AZURE_OPENAI_DEPLOYMENT`
5. optionally assigns the `Cognitive Services OpenAI User` role to the app identity

The identity running the script must be able to schedule ACR builds, for example Contributor on the registry; `AcrPush` alone is not sufficient. The script has no local build fallback: if ACR Tasks are disallowed for the registry (for example `TasksOperationsNotAllowed`), the build fails.

## Deploy all three modes with azd

From the repository root, authenticate and deploy using the root `azure.yaml` and `infra/bicep`:

```bash
azd auth login
azd env new <environment-name>
azd env set AZURE_LOCATION eastus2
azd env set AZURE_AI_MODEL_DEPLOYMENT_NAME gpt-4.1
azd up
```

`azd up` provisions shared resources and the two Container Apps from `infra/bicep/main.bicep`, then deploys all services declared in the root `azure.yaml`, including the Foundry hosted agent from `agent.yaml`. Foundry resource/custom-subdomain and ACR names default to stable resource-group-specific names. Use `azd env set AI_SERVICES_NAME <name>` or `azd env set CONTAINER_REGISTRY_NAME <name>` for explicit overrides. Existing deployments should pin their current names before upgrading; see [resource naming and collision recovery](../infra/README.md#resource-naming-and-collision-recovery).

Both Responses hosts use `langgraph.json` and `python -m aca_hosted.server --protocol responses` to start the official host with privacy-safe tracing, not a custom adapter. The ACA host's replica-local file history is not durable across restarts or scale-out; Foundry manages hosted response history. Standalone `MemorySaver` is process-local.

### Foundry agent identity model access

Foundry creates a dedicated agent identity for the hosted agent at deploy time. The `claims-foundry-agent` service's `postdeploy` hook (`scripts/grant-agent-model-access.sh` / `.ps1`) reads `AGENT_CLAIMS_FOUNDRY_AGENT_INSTANCE_IDENTITY_PRINCIPAL_ID` and assigns **Foundry User** (formerly Azure AI User), the least-privilege explicit role, on the Foundry project (`AZURE_AI_PROJECT_ID`). [Current Learn guidance](https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/hosted-agent-permissions) says same-project inference by a hosted agent is implicit. The hook skips existing assignments. If the principal ID is not set, it prints a `WARNING:` and exits successfully without making the grant; rerun the hook when the ID is available. The hook uses the Azure CLI (`az role assignment`), so `az login` must be signed in to the same tenant and subscription that azd deploys to. The deployer needs permission to create role assignments on the project (Owner, User Access Administrator, or Role Based Access Control Administrator). RBAC propagation can take several minutes after the first deployment.

The same hook independently grants **Monitoring Metrics Publisher** on `AZURE_APPLICATION_INSIGHTS_RESOURCE_ID`; the deployer also needs role-assignment permission at that scope. Telemetry uses managed identity and does not record prompts or claims content.

### Model token audiences

The ACA-hosted/Foundry-hosted image (`src/aca_hosted/app.py`) picks the Entra token audience per model path. With `FOUNDRY_HOSTING_ENVIRONMENT=1` and a project `FOUNDRY_PROJECT_ENDPOINT`, it calls the project's OpenAI v1 endpoint with `https://ai.azure.com/.default`, overridable with `AZURE_AI_TOKEN_AUDIENCE`. Otherwise it calls the account-level Azure OpenAI endpoint with `https://cognitiveservices.azure.com/.default`, overridable with `AZURE_OPENAI_TOKEN_AUDIENCE`. `AZURE_AI_TOKEN_AUDIENCE` no longer affects the account-level path.

### Local image builds fail at `pip install`

All three services in the root `azure.yaml` set `docker.remoteBuild: true`. During `azd up` or `azd deploy`, azd packs the build context (filtered by the root `.dockerignore`), uploads it to the provisioned Azure Container Registry, and runs the Dockerfile, including `pip install -r requirements.txt`, on ACR Tasks build agents. Local Docker and local access to PyPI are not required for the azd deployment, and `azd package` does not build these images locally.

Before this change, local `azd up` and `azd package` failed at `RUN pip install --no-cache-dir -r requirements.txt`. The confirmed cause was Microsoft Defender for Endpoint Network Protection, under an IT-managed policy, blocking `files.pythonhosted.org`, the host that serves wheel and `.metadata` downloads, while the `pypi.org` index stayed reachable. The same policy also blocked Docker Desktop's `com.docker.backend.exe`. Because the block surfaces as a TLS handshake failure (`SSLV3_ALERT_HANDSHAKE_FAILURE` in the container, or curl exit 35 / `SEC_E_ILLEGAL_MESSAGE` on Windows), it can look like a proxy or certificate problem. It was not one: no proxy was configured, and the certificates were genuine.

To check whether Network Protection is blocking connections on Windows, look for Defender event 1126:

```powershell
Get-WinEvent -LogName 'Microsoft-Windows-Windows Defender/Operational' -FilterXPath '*[System[EventID=1126]]' -MaxEvents 5 |
    Format-List TimeCreated, Message
```

If a remote build fails:

- azd falls back to a local Docker or Podman build only when ACR cannot schedule the build because ACR Tasks are unavailable (`TasksOperationsNotAllowed`, usually caused by subscription eligibility or policy). On a machine with this block, that fallback hits the same `pip install` failure. Other remote failures, such as Dockerfile or dependency errors, are reported directly without a local fallback. See [remote builds](https://learn.microsoft.com/azure/developer/azure-developer-cli/remote-builds#fallback-to-a-local-build).
- The signed-in identity, or the OIDC identity in CI, must be able to upload source to and schedule ACR build runs on the registry, for example Contributor on the registry or resource group. `AcrPush` alone is not sufficient, because it does not grant permission to schedule ACR builds.
- Setting `docker.remoteBuild: false` returns a service to local builds. Those require local Docker and approved access to both `pypi.org` and `files.pythonhosted.org`.

Do not disable TLS verification, add `--trusted-host`, downgrade dependencies to avoid the endpoint, or copy private certificates or proxy credentials into the image. If you need local builds, for example for `docker compose`, ask your security administrator for an approved Network Protection exception. Share only redacted diagnostics.

## GitHub Actions automation

The repository now includes two GitHub Actions workflows for Azure delivery with **OIDC/federated credentials only** — no API keys in code or configuration, and no client secrets:

- `.github/workflows/deploy.yml` runs only when started manually with `workflow_dispatch`. It runs lint and tests, then provisions and deploys all three root `azure.yaml` services with azd from the repository root when `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, and `AZURE_SUBSCRIPTION_ID` are configured. If any of those OIDC secrets is missing, it skips deployment with a notice instead of failing, so forks do not fail.
- `.github/workflows/build-image.yml` separately builds and pushes the standalone and ACA-hosted/Foundry-hosted images to ACR when run manually via `workflow_dispatch` from the Actions tab (`gh workflow run build-image.yml`). If `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, or `AZURE_SUBSCRIPTION_ID` is not configured, it skips the Azure login and image push steps with a notice. It pushes to the registry named by `CONTAINER_REGISTRY_NAME`; when that variable is unset, it discovers the single registry in `AZURE_RESOURCE_GROUP` and fails if that resource group contains zero or several registries.

### Required GitHub environment secrets

Set these in the `production` environment:

- `AZURE_CLIENT_ID`
- `AZURE_TENANT_ID`
- `AZURE_SUBSCRIPTION_ID`

The GitHub Actions identity needs permission to push to the provisioned ACR for image publishing.

### Recommended GitHub environment variables

Use environment variables for non-secret deployment settings such as:

- `AZURE_ENV_NAME`
- `AZURE_LOCATION`
- `AZURE_RESOURCE_GROUP`
- `STANDALONE_CONTAINER_APP_NAME`
- `ACA_HOSTED_CONTAINER_APP_NAME`
- `CONTAINER_APPS_ENVIRONMENT_NAME`
- `LOG_ANALYTICS_WORKSPACE_NAME`
- `MANAGED_IDENTITY_NAME`
- `AZURE_AI_MODEL_DEPLOYMENT_NAME`
- `AI_SERVICES_NAME`
- `FOUNDRY_PROJECT_NAME`
- `CONTAINER_REGISTRY_NAME`

The workflow uses OIDC for deployment. Leave `AI_SERVICES_NAME` and `CONTAINER_REGISTRY_NAME` unset to use the scoped naming defaults, or set those GitHub environment variables to preserve explicit names. At runtime, the Container Apps and Foundry-hosted agent authenticate with their configured managed identities.

## Foundry infrastructure details

`infra/bicep/main.bicep` provisions:

- Log Analytics workspace
- Container Apps environment
- user-assigned managed identity
- Container App with external ingress on port `8088`
- Microsoft Foundry resource (`Microsoft.CognitiveServices/accounts`, kind `AIServices`), model deployment, and Foundry project
- Application Insights with local authentication disabled
- identity-based ACR and Application Insights project connections
- role assignments for configured identities and registry, including Monitoring Metrics Publisher for the Foundry project managed identity on Application Insights
- standalone and ACA-hosted Container Apps

The template outputs the Container App FQDNs, Foundry project endpoint, and deployment settings after provisioning.
