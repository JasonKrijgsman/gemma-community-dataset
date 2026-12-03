# Runs `python pipeline.py daily` with the curator's Kaggle token, for a daily Windows task.
# The token is decrypted from %USERPROFILE%\.kaggle\token.dpapi for this run only, never printed
# or written anywhere, and reaches WSL only through WSLENV (same approach as
# gemma-agent-competition\tools\with-kaggle-token.ps1).
#
# Logs go to <Root>\logs (the NAS), never under %LOCALAPPDATA%: the Claude desktop app's MSIX
# container swallows AppData writes from tasks registered inside it.
#
#   .\tools\daily-collect.ps1                 run once now
#   .\tools\daily-collect.ps1 -DryRun         show the steps, run nothing
#   .\tools\daily-collect.ps1 -Register       register the daily task (the curator's step)
#   .\tools\daily-collect.ps1 -Unregister     remove it
param(
    [string]$Root = 'S:\gemma-community-dataset',
    [string]$At = '04:30',
    [int]$Workers = 8,
    [switch]$DryRun,
    [switch]$Register,
    [switch]$Unregister
)
$ErrorActionPreference = 'Stop'
$TaskName = 'Gemma community dataset daily'
$Repo = Split-Path -Parent $PSScriptRoot

if ($Unregister) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Output "Removed task '$TaskName'."
    exit 0
}
if ($Register) {
    $script = Join-Path $PSScriptRoot 'daily-collect.ps1'
    $arg = "--headless powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$script`" -Root `"$Root`" -Workers $Workers"
    $action = New-ScheduledTaskAction -Execute 'conhost.exe' -Argument $arg -WorkingDirectory $Repo
    $trigger = New-ScheduledTaskTrigger -Daily -At $At
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 20)
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings | Out-Null
    Write-Output "Registered '$TaskName' daily at $At."
    exit 0
}

$logDir = Join-Path $Root 'logs'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$verdictFile = Join-Path $logDir 'task-verdict.txt'
$stamp = Get-Date -Format 'yyyy-MM-dd HH:mm:ss'
function Write-Verdict([string]$text) {
    Set-Content -Path $verdictFile -Value "$stamp $text" -Encoding utf8
}

$file = Join-Path $env:USERPROFILE '.kaggle\token.dpapi'
if (-not (Test-Path $file)) { Write-Verdict "FAIL: no Kaggle token at $file"; exit 1 }
$python = (Get-Command python.exe -CommandType Application | Select-Object -First 1).Source

$secure = Get-Content $file | ConvertTo-SecureString
$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
$oldWslEnv = $env:WSLENV
$code = 1
try {
    $env:KAGGLE_API_TOKEN = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
    if ($oldWslEnv) { $env:WSLENV = $oldWslEnv + ':KAGGLE_API_TOKEN/u' } else { $env:WSLENV = 'KAGGLE_API_TOKEN/u' }
    $env:PYTHONIOENCODING = 'utf-8'
    $pyArgs = @((Join-Path $Repo 'pipeline.py'), 'daily', '--root', $Root, '--workers', "$Workers")
    if ($DryRun) { $pyArgs += '--dry-run' }
    # pipeline.py writes its own log and summary under <Root>\logs; its output here is not kept.
    $ErrorActionPreference = 'Continue'
    & $python @pyArgs | Out-Null
    $code = $LASTEXITCODE
}
finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
    Remove-Item Env:KAGGLE_API_TOKEN -ErrorAction SilentlyContinue
    $env:WSLENV = $oldWslEnv
}
$last = Join-Path $logDir 'last-verdict.txt'
$detail = if (Test-Path $last) { (Get-Content $last -Raw).Trim() } else { 'no verdict written' }
if ($code -eq 0) { Write-Verdict "PASS: $detail" } else { Write-Verdict "FAIL (exit $code): $detail" }
exit $code
