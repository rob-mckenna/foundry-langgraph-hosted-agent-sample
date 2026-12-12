# Infrastructure options

This repository keeps Azure infrastructure in `infra/` with the Bicep implementation used by the root `azure.yaml`. The canonical `azd` path provisions shared Foundry resources plus the standalone and ACA-hosted Container Apps.

## Layout

- `bicep/main.bicep` - root azd/Bicep deployment for the shared resources and Container Apps
- `bicep/main.parameters.json` - azd mappings for optional Foundry account and ACR name overrides
- `bicep/parameters.json` - example parameter values for manual Bicep deployments

## Bicep / azd

The repository-root `azure.yaml` points azd at `infra/bicep` and describes all three deployment services. Run `azd up` from the repository root.

Example manual deployment:

```bash
az deployment group create \
  --resource-group <resource-group> \
  --template-file infra/bicep/main.bicep \
  --parameters @infra/bicep/parameters.json
```

At runtime, deployed apps use their configured managed identities through `DefaultAzureCredential`. Both Foundry project connections—ACR and Application Insights—use identity-based authentication and store no keys; Application Insights local authentication is disabled. The one remaining shared key is the Log Analytics workspace key used by the Container Apps environment for log ingestion, which Bicep retrieves at deployment time with `listKeys()`. LangGraph uses `MemorySaver`, so conversation state is process-local and not durable across restarts.

### Resource naming and collision recovery

The former `AI_SERVICES_NAME` default, `claims-foundry-ai`, was used for both the Cognitive Services account name and its globally unique `customSubDomainName`. A `CustomDomainInUse` validation failure means another account already reserves that subdomain; it is not an application health failure. The former ACR default, `claimsfoundryacr`, also required global uniqueness.

With no override (or an empty override), Bicep now uses:

| Resource | Effective default |
|---|---|
| Foundry AI Services account and custom subdomain | `claims-foundry-ai-<token>` |
| Azure Container Registry | `claimsfoundryacr<token>` |

`<token>` is the full 13-character `uniqueString(resourceGroup().id)`. It stays stable for retries in the same subscription and resource group, and changes for a different subscription or resource group. Two azd environments targeting the same resource group intentionally share these defaults. Other resource names are unchanged.

`main.parameters.json` maps the two name inputs to azd environment variables; the separate `parameters.json` manual example is not loaded by azd. Previously no azd parameter mapping existed, so setting these environment variables alone did not override the Bicep defaults. Explicit nonempty names are now passed through unchanged, including the account custom subdomain:

```powershell
azd env set AI_SERVICES_NAME <your-available-account-name>
azd env set CONTAINER_REGISTRY_NAME <your-available-alphanumeric-registry-name>
```

**Existing deployments:** changing a resource name can create a new account/project or registry; it does not rename the existing resource or migrate its data, images, or agent registrations. Before provisioning an existing deployment, pin its actual current names with the commands above. For deployments that already own the former defaults, that means `azd env set AI_SERVICES_NAME claims-foundry-ai` and `azd env set CONTAINER_REGISTRY_NAME claimsfoundryacr`. Do not pin a name owned by another deployment to work around a collision. Review the preview for unintended changes.

**Retry the reported failed deployment:** the selected azd environment is `foundry-langgraph-hosted-agent-sample`, targeting `rg-foundry-lg-agent-demo1`; it has a stored `AI_SERVICES_NAME=claims-foundry-ai`. After applying this fix, clear that stale override to use the scoped default. From the repository root:

```powershell
azd env select foundry-langgraph-hosted-agent-sample
azd env set AZURE_RESOURCE_GROUP rg-foundry-lg-agent-demo1
azd env unset AI_SERVICES_NAME CONTAINER_REGISTRY_NAME --force
azd provision --preview
# Only after reviewing a successful preview:
azd up
```

Clearing an unset name may produce a harmless warning. These commands do not delete or purge resources; do not delete an unfamiliar account to reclaim its domain. If intentionally preserving an already provisioned account or registry in this resource group, set its verified current name instead of clearing that override.

`--preview` is supported by azd 1.40.2 (`azd provision --help`). It may require Azure credentials and performs a cloud-side preview; `azd up` then provisions and deploys. Local Bicep compilation does not prove global name availability, soft-delete reservations, permissions, region/model availability, or quota. If a generated name is still reserved, use an available explicit override and preview again.

### Hosted-agent trace ingestion

For hosted agents, traces emitted by agent code use the hosted agent's Agent Identity. That identity is created when the hosted agent is deployed, so assign it the **Monitoring Metrics Publisher** role on the Application Insights resource after `azd deploy`. This sample's code does not emit custom traces today. See [Trace ingestion with Microsoft Entra authentication](https://learn.microsoft.com/en-us/azure/foundry/observability/how-to/trace-ingestion-entra-authentication).
