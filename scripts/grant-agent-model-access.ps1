# postdeploy hook for claims-foundry-agent: grants the Foundry hosted agent's
# platform-created identity permission to call model deployments through the
# project endpoint. The identity is created at deploy time, so Bicep cannot
# assign this role during provisioning.
#
# Role: Cognitive Services OpenAI User (least privilege that includes
# Microsoft.CognitiveServices/accounts/OpenAI/deployments/chat/completions/action),
# scoped to the Foundry project.

$ErrorActionPreference = "Stop"

$roleId = "5e0bd9bd-7b93-4f28-af87-19fc36ad61bd"
$telemetryRoleId = "3913510d-42f4-4e42-8a64-420c390055eb"

function Get-AzdValue([string]$name) {
    $value = [Environment]::GetEnvironmentVariable($name)
    if (-not $value) {
        $value = azd env get-value $name 2>$null
        if ($LASTEXITCODE -ne 0) { $value = "" }
    }
    return "$value".Trim()
}

$principalId = Get-AzdValue "AGENT_CLAIMS_FOUNDRY_AGENT_INSTANCE_IDENTITY_PRINCIPAL_ID"
if (-not $principalId) {
    Write-Host "WARNING: AGENT_CLAIMS_FOUNDRY_AGENT_INSTANCE_IDENTITY_PRINCIPAL_ID is not set, so the Foundry agent identity was not granted model access."
    Write-Host "WARNING: The Foundry hosted agent will get 401 PermissionDenied on model calls until Cognitive Services OpenAI User is granted."
    Write-Host "WARNING: After the agent is deployed, rerun 'azd deploy claims-foundry-agent' or 'pwsh scripts/grant-agent-model-access.ps1'."
    exit 0
}

$scope = Get-AzdValue "AZURE_AI_PROJECT_ID"
$appInsightsScope = Get-AzdValue "AZURE_APPLICATION_INSIGHTS_RESOURCE_ID"

function Grant-Role([string]$role, [string]$targetScope, [string]$label) {
    $existing = az role assignment list --scope $targetScope --role $role --query "[?principalId=='$principalId'] | length(@)" -o tsv
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to list role assignments at $targetScope."
    }
    $existing = "$existing".Trim()
    if (-not $existing) { $existing = "0" }
    if ($existing -notmatch '^\d+$') {
        throw "Unexpected role assignment count '$existing' from az role assignment list."
    }
    if ([int]$existing -gt 0) {
        Write-Host "Agent identity $principalId already has $label on $targetScope."
        return
    }
    Write-Host "Granting $label to agent identity $principalId on $targetScope ..."
    az role assignment create `
        --assignee-object-id $principalId `
        --assignee-principal-type ServicePrincipal `
        --role $role `
        --scope $targetScope `
        --output none
    if ($LASTEXITCODE -ne 0) {
        throw "Role assignment failed. The deployer needs Owner, User Access Administrator, or Role Based Access Control Administrator on $targetScope."
    }
}

$failed = $false
if (-not $scope) {
    [Console]::Error.WriteLine("ERROR: AZURE_AI_PROJECT_ID is not set; cannot determine the Foundry project scope for the role assignment.")
    $failed = $true
} else {
    try {
        Grant-Role $roleId $scope "Cognitive Services OpenAI User"
    } catch {
        [Console]::Error.WriteLine("ERROR: $($_.Exception.Message)")
        $failed = $true
    }
}
if (-not $appInsightsScope) {
    [Console]::Error.WriteLine("ERROR: AZURE_APPLICATION_INSIGHTS_RESOURCE_ID is not set; cannot grant telemetry access.")
    $failed = $true
} else {
    try {
        Grant-Role $telemetryRoleId $appInsightsScope "Monitoring Metrics Publisher"
    } catch {
        [Console]::Error.WriteLine("ERROR: $($_.Exception.Message)")
        $failed = $true
    }
}
if ($failed) { exit 1 }
Write-Host "Role assignments checked. RBAC propagation can take several minutes."
