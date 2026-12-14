# Infrastructure options

This repository keeps Azure infrastructure in `infra/` with the Bicep implementation used by the root `azure.yaml`. The canonical `azd` path provisions shared Foundry resources plus the standalone and ACA-hosted Container Apps.

## Layout

- `bicep/main.bicep` - root azd/Bicep deployment for the shared resources and Container Apps
- `bicep/main.parameters.json` - azd mappings from azd environment variables (location, resource names, model deployment name) to `main.bicep` parameters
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

`parameters.json` sets only parameters declared in `main.bicep`. It omits the globally unique AI Services and ACR names so Bicep generates resource-group-specific defaults (see below). `main.parameters.json` contains azd `${VAR}` placeholders and is only for azd. The manual deployment creates the Container Apps with a placeholder image; run `azd deploy` to build and deploy the app images.

At runtime, deployed apps use their configured managed identities through `DefaultAzureCredential`. Both Foundry project connections—ACR and Application Insights—use identity-based authentication and store no keys; Application Insights local authentication is disabled. The Container Apps environment uses the `azure-monitor` logs destination with a diagnostic setting that routes `ContainerAppConsoleLogs` and `ContainerAppSystemLogs` to the Log Analytics workspace, so no workspace shared key is retrieved or stored. See [Log storage and monitoring options in Azure Container Apps](https://learn.microsoft.com/en-us/azure/container-apps/log-options). Standalone LangGraph uses process-local `MemorySaver`. The ACA Responses host uses a replica-local file store with no persistent volume, so history is not durable across restarts or scale-out; Foundry manages hosted response history.

### Resource naming and collision recovery

The former `AI_SERVICES_NAME` default, `claims-foundry-ai`, was used for both the Cognitive Services account name and its globally unique `customSubDomainName`. A `CustomDomainInUse` validation failure means another account already reserves that subdomain; it is not an application health failure. The former ACR default, `claimsfoundryacr`, also required global uniqueness.

With no override (or an empty override), Bicep now uses:

| Resource | Effective default |
|---|---|
| Foundry AI Services account and custom subdomain | `claims-foundry-ai-<token>` |
| Azure Container Registry | `claimsfoundryacr<token>` |

`<token>` is the full 13-character `uniqueString(resourceGroup().id)`. It stays stable for retries in the same subscription and resource group, and changes for a different subscription or resource group. Two azd environments targeting the same resource group intentionally share these defaults. Other resource names are unchanged.

`main.parameters.json` maps these two name inputs (and the other resource-name, location, and model deployment settings used by `deploy.yml`) to azd environment variables; the separate `parameters.json` manual example is not loaded by azd. Previously no azd parameter mapping existed, so setting these environment variables alone did not override the Bicep defaults. Explicit nonempty names are now passed through unchanged, including the account custom subdomain:

```powershell
azd env set AI_SERVICES_NAME <your-available-account-name>
azd env set CONTAINER_REGISTRY_NAME <your-available-alphanumeric-registry-name>
```

**Existing deployments:** changing a resource name can create a new account/project or registry; it does not rename the existing resource or migrate its data, images, or agent registrations. Before provisioning an existing deployment, pin its actual current names with the commands above. For deployments that already own the former defaults, that means `azd env set AI_SERVICES_NAME claims-foundry-ai` and `azd env set CONTAINER_REGISTRY_NAME claimsfoundryacr`. Do not pin a name owned by another deployment to work around a collision. Review the preview for unintended changes.

**Recover from a name collision:** if an azd environment has a stale stored `AI_SERVICES_NAME` or `CONTAINER_REGISTRY_NAME` (for example a former default that another deployment owns), clear it to use the scoped defaults. From the repository root, replacing the placeholders with your values:

```powershell
azd env select <env-name>
azd env set AZURE_RESOURCE_GROUP <resource-group>
azd env unset AI_SERVICES_NAME CONTAINER_REGISTRY_NAME --force
azd provision --preview
# Only after reviewing a successful preview:
azd up
```

Clearing an unset name may produce a harmless warning. These commands do not delete or purge resources; do not delete an unfamiliar account to reclaim its domain. If intentionally preserving an already provisioned account or registry in this resource group, set its verified current name instead of clearing that override.

**Recreated resource groups and soft delete:** the generated names depend only on the resource group ID, so deleting and recreating a resource group with the same name in the same subscription produces the same generated names. A deleted AI Services account is soft-deleted and keeps reserving its name and custom subdomain, so provisioning into the recreated resource group can fail with `CustomDomainInUse` or a similar conflict. Either purge the soft-deleted account, if it is yours and you no longer need it, or use a new resource group name:

```powershell
az cognitiveservices account list-deleted --query "[].{name:name, location:location}" --output table
az cognitiveservices account purge --name <name> --resource-group <resource-group> --location <location>
```

Purging is permanent.

`--preview` is supported by azd 1.40.2 (`azd provision --help`). It may require Azure credentials and performs a cloud-side preview; `azd up` then provisions and deploys. Local Bicep compilation does not prove global name availability, soft-delete reservations, permissions, region/model availability, or quota. If a generated name is still reserved, use an available explicit override and preview again.

### Hosted-agent trace ingestion

For hosted agents, traces emitted by agent code use the hosted agent's Agent Identity. The postdeploy hook grants it **Monitoring Metrics Publisher** on Application Insights; Bicep grants the same role to the ACA user-assigned identity. Content recording is disabled. See [Trace ingestion with Microsoft Entra authentication](https://learn.microsoft.com/en-us/azure/foundry/observability/how-to/trace-ingestion-entra-authentication).
