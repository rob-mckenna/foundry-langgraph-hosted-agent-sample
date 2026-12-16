import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
METRICS_ROLE = "3913510d-42f4-4e42-8a64-420c390055eb"
MODEL_ROLE = "53ca6127-db72-4b80-b1b0-d745d6d5456d"
ACR_PULL_ROLE = "7f951dda-4ed3-4680-a7ca-43fe172d538d"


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
        assert re.search(r'if \[ "\$existing" -gt 0 \]; then\s+.*?\s+return\s+fi', function, re.DOTALL)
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
        assert re.search(r'if \(\[int\]\$existing -gt 0\) \{\s+.*?\s+return\s+\}', function, re.DOTALL)
        assert "--role $role" in function[function.index("az role assignment create"):]
        assert "--scope $targetScope" in function[function.index("az role assignment create"):]
        assert "--assignee-object-id $principalId" in function
        calls = source.split("function Grant-Role(", 1)[1].split("\n}\n", 1)[1]
        assert 'Grant-Role $roleId $scope "Foundry User"' in calls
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


def test_bicep_assigns_only_acr_pull_to_app_identity_at_registry_scope():
    source = (ROOT / "infra" / "bicep" / "main.bicep").read_text()
    assert f"var acrPullRoleDefinitionId = '{ACR_PULL_ROLE}'" in source
    assignment = source.split("resource acrPullRoleAssignment ", 1)[1].split("\n}", 1)[0]
    assert "Microsoft.Authorization/roleAssignments@" in assignment
    assert "scope: containerRegistry" in assignment
    assert "principalId: managedIdentity.properties.principalId" in assignment
    assert "roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', acrPullRoleDefinitionId)" in assignment
    assert "acrPushRoleDefinitionId" not in source
    assert "resource acrPushForDeployerRoleAssignment " not in source


@pytest.mark.parametrize("shell", ["bash", "pwsh"])
@pytest.mark.parametrize("failure", ["model-list", "model-create", "missing-model-scope", "telemetry-list"])
def test_grant_failures_do_not_skip_other_role(tmp_path, shell, failure):
    executable = shutil.which(shell)
    if executable is None or (shell == "bash" and sys.platform == "win32" and "system32" in executable.lower()):
        pytest.skip(f"usable {shell} is not available")
    (tmp_path / "azd.cmd").write_text("@exit /b 1\n")
    azd = tmp_path / "azd"
    azd.write_text("#!/bin/sh\nexit 1\n", newline="\n")
    azd.chmod(azd.stat().st_mode | stat.S_IEXEC)
    (tmp_path / "az.cmd").write_text(
        '@echo off\n'
        'echo %*>>"%AZ_LOG%"\n'
        'if "%~3"=="%FAIL_VERB%" (\n'
        '  echo %* | findstr /L /C:"%FAIL_ROLE%" >nul\n'
        '  if not errorlevel 1 exit /b 1\n'
        ')\n'
        'if "%~3"=="list" echo 0\n'
        'exit /b 0\n'
    )
    az = tmp_path / "az"
    az.write_text(
        '#!/bin/sh\n'
        'echo "$*" >> "$AZ_LOG"\n'
        'if [ "$3" = "$FAIL_VERB" ]; then\n'
        '  case "$*" in *"$FAIL_ROLE"*) exit 1 ;; esac\n'
        'fi\n'
        'if [ "$3" = "list" ]; then echo 0; fi\n'
        'exit 0\n', newline="\n"
    )
    az.chmod(az.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "calls.log"
    env = os.environ.copy()
    env.update({
        "PATH": f"{tmp_path}{os.pathsep}{env.get('PATH', '')}",
        "AZ_LOG": str(log),
        "AGENT_CLAIMS_FOUNDRY_AGENT_INSTANCE_IDENTITY_PRINCIPAL_ID": "principal",
        "AZURE_APPLICATION_INSIGHTS_RESOURCE_ID": "insights-scope",
        "AZURE_AI_PROJECT_ID": "project-scope" if failure != "missing-model-scope" else "",
        "FAIL_ROLE": METRICS_ROLE if failure == "telemetry-list" else MODEL_ROLE,
        "FAIL_VERB": "create" if failure == "model-create" else "list",
    })
    script = ROOT / "scripts" / ("grant-agent-model-access.sh" if shell == "bash" else "grant-agent-model-access.ps1")
    command = [executable, str(script)] if shell == "bash" else [executable, "-NoProfile", "-NonInteractive", "-File", str(script)]
    result = subprocess.run(command, check=False, cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120)
    assert result.returncode != 0, result.stdout + result.stderr
    calls = log.read_text()
    successful_role = MODEL_ROLE if failure == "telemetry-list" else METRICS_ROLE
    assert any("assignment list" in line and successful_role in line for line in calls.splitlines()), calls
    assert any("assignment create" in line and successful_role in line for line in calls.splitlines()), calls
