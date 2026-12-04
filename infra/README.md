# Infrastructure options

This repository keeps Azure infrastructure in `infra/` with the Bicep implementation used by the root `azure.yaml`. The canonical `azd` path provisions shared Foundry resources plus the standalone and ACA-hosted Container Apps.

## Layout

- `bicep/main.bicep` - root azd/Bicep deployment for the shared resources and Container Apps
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

### Hosted-agent trace ingestion

For hosted agents, traces emitted by agent code use the hosted agent's Agent Identity. That identity is created when the hosted agent is deployed, so assign it the **Monitoring Metrics Publisher** role on the Application Insights resource after `azd deploy`. This sample's code does not emit custom traces today. See [Trace ingestion with Microsoft Entra authentication](https://learn.microsoft.com/en-us/azure/foundry/observability/how-to/trace-ingestion-entra-authentication).
