import re
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
METRICS_ROLE = "3913510d-42f4-4e42-8a64-420c390055eb"


@pytest.mark.parametrize("filename", ["grant-agent-model-access.sh", "grant-agent-model-access.ps1"])
def test_hook_checks_and_grants_telemetry_independently(filename):
    source = (ROOT / "scripts" / filename).read_text()
    if filename.endswith(".sh"):
        assert f'TELEMETRY_ROLE_ID="{METRICS_ROLE}"' in source
        assert "APP_INSIGHTS_SCOPE=$(azd_value AZURE_APPLICATION_INSIGHTS_RESOURCE_ID)" in source
        function = source.split("grant_role() {", 1)[1].split("\n}", 1)[0]
        assert 'az role assignment list --scope "$target_scope" --role "$role"' in function
        assert "[?principalId=='$PRINCIPAL_ID'] | length(@)" in function
        assert function.index("az role assignment list") < function.index('if [ "$existing" -gt 0 ]') < function.index("az role assignment create")
        assert re.search(r'if \[ "\$existing" -gt 0 \]; then\s+.*?\s+return\s+fi', function, re.S)
        assert '--role "$role"' in function[function.index("az role assignment create"):]
        assert '--scope "$target_scope"' in function[function.index("az role assignment create"):]
        assert '--assignee-object-id "$PRINCIPAL_ID"' in function
        calls = source.split("grant_role() {", 1)[1].split("\n}\n", 1)[1]
        assert 'grant_role "$ROLE_ID" "$SCOPE"' in calls
        assert 'grant_role "$TELEMETRY_ROLE_ID" "$APP_INSIGHTS_SCOPE"' in calls
        assert "exit 0" not in calls
    else:
        assert f'$telemetryRoleId = "{METRICS_ROLE}"' in source
        assert '$appInsightsScope = Get-AzdValue "AZURE_APPLICATION_INSIGHTS_RESOURCE_ID"' in source
        function = source.split("function Grant-Role(", 1)[1].split("\n}", 1)[0]
        assert "az role assignment list --scope $targetScope --role $role" in function
        assert "[?principalId=='$principalId'] | length(@)" in function
        assert function.index("az role assignment list") < function.index("if ([int]$existing -gt 0)") < function.index("az role assignment create")
        assert re.search(r'if \(\[int\]\$existing -gt 0\) \{\s+.*?\s+return\s+\}', function, re.S)
        assert "--role $role" in function[function.index("az role assignment create"):]
        assert "--scope $targetScope" in function[function.index("az role assignment create"):]
        assert "--assignee-object-id $principalId" in function
        calls = source.split("function Grant-Role(", 1)[1].split("\n}\n", 1)[1]
        assert 'Grant-Role $roleId $scope "Cognitive Services OpenAI User"' in calls
        assert 'Grant-Role $telemetryRoleId $appInsightsScope "Monitoring Metrics Publisher"' in calls
        assert "exit 0" not in calls


def test_bicep_assigns_metrics_publisher_to_app_identity_at_insights_scope():
    source = (ROOT / "infra" / "bicep" / "main.bicep").read_text()
    assert f"var monitoringMetricsPublisherRoleDefinitionId = '{METRICS_ROLE}'" in source
    assignment = source.split("resource monitoringMetricsPublisherForAppRoleAssignment ", 1)[1].split("\n}", 1)[0]
    assert "Microsoft.Authorization/roleAssignments@" in assignment
    assert "scope: applicationInsights" in assignment
    assert "principalId: managedIdentity.properties.principalId" in assignment
    assert "roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', monitoringMetricsPublisherRoleDefinitionId)" in assignment
