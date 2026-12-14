#!/bin/sh
# postdeploy hook for claims-foundry-agent: grants the Foundry hosted agent's
# platform-created identity permission to call model deployments through the
# project endpoint. The identity is created at deploy time, so Bicep cannot
# assign this role during provisioning.
#
# Role: Cognitive Services OpenAI User (least privilege that includes
# Microsoft.CognitiveServices/accounts/OpenAI/deployments/chat/completions/action),
# scoped to the Foundry project.

set -eu

# Keep Git Bash on Windows from rewriting /subscriptions/... scopes as file paths.
export MSYS_NO_PATHCONV=1

ROLE_ID="5e0bd9bd-7b93-4f28-af87-19fc36ad61bd"
TELEMETRY_ROLE_ID="3913510d-42f4-4e42-8a64-420c390055eb"

azd_value() {
  eval "value=\${$1:-}"
  if [ -z "$value" ]; then
    value=$(azd env get-value "$1" 2>/dev/null) || value=""
  fi
  printf '%s' "$value" | tr -d '\r' | sed 's/^[[:space:]]*//;s/[[:space:]]*$//'
}

PRINCIPAL_ID=$(azd_value AGENT_CLAIMS_FOUNDRY_AGENT_INSTANCE_IDENTITY_PRINCIPAL_ID)
if [ -z "$PRINCIPAL_ID" ]; then
  echo "WARNING: AGENT_CLAIMS_FOUNDRY_AGENT_INSTANCE_IDENTITY_PRINCIPAL_ID is not set, so the Foundry agent identity was not granted model access." >&2
  echo "WARNING: The Foundry hosted agent will get 401 PermissionDenied on model calls until Cognitive Services OpenAI User is granted." >&2
  echo "WARNING: After the agent is deployed, rerun 'azd deploy claims-foundry-agent' or 'sh scripts/grant-agent-model-access.sh'." >&2
  exit 0
fi

SCOPE=$(azd_value AZURE_AI_PROJECT_ID)
APP_INSIGHTS_SCOPE=$(azd_value AZURE_APPLICATION_INSIGHTS_RESOURCE_ID)

grant_role() {
  role=$1
  target_scope=$2
  label=$3
  if ! existing=$(az role assignment list --scope "$target_scope" --role "$role" \
      --query "[?principalId=='$PRINCIPAL_ID'] | length(@)" -o tsv); then
    echo "ERROR: Failed to list role assignments at $target_scope." >&2
    return 1
  fi
  existing=$(printf '%s' "$existing" | tr -d '[:space:]')
  case "${existing:=0}" in
    *[!0-9]*)
      echo "ERROR: Unexpected role assignment count '$existing' from az role assignment list." >&2
      return 1
      ;;
  esac
  if [ "$existing" -gt 0 ]; then
    echo "Agent identity $PRINCIPAL_ID already has $label on $target_scope."
    return
  fi
  echo "Granting $label to agent identity $PRINCIPAL_ID on $target_scope ..."
  if ! az role assignment create \
      --assignee-object-id "$PRINCIPAL_ID" \
      --assignee-principal-type ServicePrincipal \
      --role "$role" \
      --scope "$target_scope" \
      --output none; then
    echo "ERROR: Role assignment failed. The deployer needs Owner, User Access Administrator, or Role Based Access Control Administrator on $target_scope." >&2
    return 1
  fi
}

status=0
if [ -z "$SCOPE" ]; then
  echo "ERROR: AZURE_AI_PROJECT_ID is not set; cannot determine the Foundry project scope for the role assignment." >&2
  status=1
elif ! grant_role "$ROLE_ID" "$SCOPE" "Cognitive Services OpenAI User"; then
  status=1
fi
if [ -z "$APP_INSIGHTS_SCOPE" ]; then
  echo "ERROR: AZURE_APPLICATION_INSIGHTS_RESOURCE_ID is not set; cannot grant telemetry access." >&2
  status=1
elif ! grant_role "$TELEMETRY_ROLE_ID" "$APP_INSIGHTS_SCOPE" "Monitoring Metrics Publisher"; then
  status=1
fi
if [ "$status" -ne 0 ]; then
  exit "$status"
fi
echo "Role assignments checked. RBAC propagation can take several minutes."
