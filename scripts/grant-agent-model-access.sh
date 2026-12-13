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
if [ -z "$SCOPE" ]; then
  echo "ERROR: AZURE_AI_PROJECT_ID is not set; cannot determine the Foundry project scope for the role assignment." >&2
  exit 1
fi

if ! EXISTING=$(az role assignment list --scope "$SCOPE" --role "$ROLE_ID" \
    --query "[?principalId=='$PRINCIPAL_ID'] | length(@)" -o tsv); then
  echo "ERROR: Failed to list role assignments at $SCOPE." >&2
  exit 1
fi
# Strip whitespace/CR (Git Bash) so the integer test cannot fail on "1\r" or blank output.
EXISTING=$(printf '%s' "$EXISTING" | tr -d '[:space:]')
case "${EXISTING:=0}" in
  *[!0-9]*)
    echo "ERROR: Unexpected role assignment count '$EXISTING' from az role assignment list." >&2
    exit 1
    ;;
esac
if [ "$EXISTING" -gt 0 ]; then
  echo "Agent identity $PRINCIPAL_ID already has Cognitive Services OpenAI User on the Foundry project."
  exit 0
fi

echo "Granting Cognitive Services OpenAI User to agent identity $PRINCIPAL_ID on $SCOPE ..."
if ! az role assignment create \
    --assignee-object-id "$PRINCIPAL_ID" \
    --assignee-principal-type ServicePrincipal \
    --role "$ROLE_ID" \
    --scope "$SCOPE" \
    --output none; then
  echo "ERROR: Role assignment failed. The deployer needs Owner, User Access Administrator, or Role Based Access Control Administrator on $SCOPE." >&2
  exit 1
fi
echo "Role assigned. RBAC propagation can take several minutes before the agent can call the model."
