<#
.SYNOPSIS
The reaper: deletes every grading VM (label purpose=community-regrade) older than 2 hours.

.DESCRIPTION
    powershell -NoProfile -ExecutionPolicy Bypass -File tools\vm\reap.ps1 [-Project gemma-community-grader] [-MaxAgeMinutes 120] [-DryRun]

Google already deletes each grading VM after 2 hours (max-run-duration with DELETE); this is the
second line, for a VM that lost its lifetime setting or a batch script that died. It costs nothing
and starts nothing. It runs as the narrow service account unless -UseOwnerLogin is given.
run-batch.ps1 calls the same code before and after every batch.
#>
param(
    [string]$Project = 'gemma-community-grader',
    [int]$MaxAgeMinutes = 120,
    [string]$ServiceAccount = '',
    [switch]$UseOwnerLogin,
    [switch]$DryRun
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0
. "$PSScriptRoot\common.ps1"
$script:CgDryRun = [bool]$DryRun
try {
    Write-CgStep 'reaper'
    if (-not $UseOwnerLogin) {
        if (-not $ServiceAccount) { $ServiceAccount = "community-grader-runner@$Project.iam.gserviceaccount.com" }
        $script:CgImpersonate = $ServiceAccount
    }
    $n = Invoke-CgReap $Project $MaxAgeMinutes
    if ($n -lt 0) { Stop-CgFail 'the instance list failed' }
    Write-CgPass "$n VM(s) older than $MaxAgeMinutes minutes removed"
    exit 0
} catch {
    Write-Host "FAIL: $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}
