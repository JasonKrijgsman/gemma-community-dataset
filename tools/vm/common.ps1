# Shared helpers for the cloud grading scripts (first-run.ps1, run-batch.ps1, reap.ps1).
# Dot-source it: . "$PSScriptRoot\common.ps1". Windows PowerShell 5.1 compatible.
# Nothing here starts a paid resource by itself.

$script:CgDryRun = $false
$script:CgStep = 'start'
$script:CgGcloud = $null
$script:CgImpersonate = $null

function Write-CgStep([string]$Text) { $script:CgStep = $Text; Write-Host "== $Text" }
function Write-CgPass([string]$Detail = '') {
    if ($Detail) { Write-Host "PASS ${script:CgStep}: $Detail" } else { Write-Host "PASS $script:CgStep" }
}
function Stop-CgFail([string]$Message) {
    Write-Host "FAIL ${script:CgStep}: $Message" -ForegroundColor Red
    throw "FAIL ${script:CgStep}: $Message"
}

function Get-CgProp($Object, [string]$Name) {
    if ($null -eq $Object) { return $null }
    $p = $Object.PSObject.Properties[$Name]
    if ($p) { return $p.Value }
    return $null
}

function Find-CgGcloud {
    $default = Join-Path $env:LOCALAPPDATA 'Google\Cloud SDK\google-cloud-sdk\bin\gcloud.cmd'
    if (Test-Path -LiteralPath $default) { return $default }
    $found = Get-Command 'gcloud.cmd' -CommandType Application -ErrorAction SilentlyContinue
    if ($found) { return @($found)[0].Source }
    throw 'gcloud is not installed (expected under %LOCALAPPDATA%\Google\Cloud SDK)'
}

function Format-CgArgv([string]$Exe, [string[]]$Arguments) {
    $parts = @($Exe) + @($Arguments | ForEach-Object { if ($_ -match '\s') { '"' + $_ + '"' } else { $_ } })
    return ($parts -join ' ')
}

# Run a native command. stderr is folded into the text. Never throws on a non-zero exit code.
# -Paid commands are only printed in a dry run; read-only commands run in a dry run too.
function Invoke-CgNative([string]$Exe, [string[]]$Arguments, [switch]$Paid, [int]$TimeoutSeconds = 0) {
    if ($script:CgDryRun -and $Paid) {
        Write-Host ('  (dry run) ' + (Format-CgArgv $Exe $Arguments))
        return [pscustomobject]@{ Code = 0; Text = '' }
    }
    $old = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $lines = & $Exe @Arguments 2>&1 | ForEach-Object { "$_" }
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $old
    }
    return [pscustomobject]@{ Code = $code; Text = (@($lines) -join "`n") }
}

# gcloud with --quiet and --project. Impersonation (the narrow service account) applies when set.
function Invoke-CgGcloud([string]$Project, [string[]]$Arguments, [switch]$Paid, [switch]$Owner) {
    if (-not $script:CgGcloud) { $script:CgGcloud = Find-CgGcloud }
    $extra = @("--project=$Project", '--quiet')
    if ($script:CgImpersonate -and -not $Owner) { $extra += "--impersonate-service-account=$script:CgImpersonate" }
    return Invoke-CgNative $script:CgGcloud ($Arguments + $extra) -Paid:$Paid
}

function Read-CgJson([object]$Result, [string]$What) {
    if ($Result.Code -ne 0) { Stop-CgFail "$What failed: $($Result.Text)" }
    $text = $Result.Text
    if (-not $text) { return $null }
    # stderr notes are merged into Text, and some contain brackets ("...executed as [account]",
    # "Listed 0 items."). JSON output starts on its own line with [ or {: drop the lines before it.
    $lines = $text -split "`n"
    $start = -1
    for ($i = 0; $i -lt $lines.Count; $i++) {
        $l = $lines[$i].TrimStart()
        if ($l.StartsWith('[') -or $l.StartsWith('{')) {
            $rest = ($lines[$i..($lines.Count - 1)] -join "`n")
            try { return ($rest | ConvertFrom-Json) } catch { continue }
        }
    }
    if ($text -match 'Listed 0 items') { return @() }
    Stop-CgFail "$What gave no JSON"
}

function Get-CgUtc { return (Get-Date).ToUniversalTime() }
function Format-CgUtc([datetime]$T) { return $T.ToString('yyyy-MM-ddTHH:mm:ssZ') }
# Through DateTimeOffset: a [datetime]'...Z' literal parses as local time and would shift the
# VM's deadline by the time zone offset.
function Get-CgUnix([datetime]$T) { return [int64]([DateTimeOffset]::new($T.ToUniversalTime())).ToUnixTimeSeconds() }

# UTF-8 without a byte-order mark: other tools read these files.
function Write-CgText([string]$Path, [string]$Text) {
    $dir = Split-Path -Parent $Path
    if ($dir -and -not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
    [IO.File]::WriteAllText($Path, $Text, (New-Object System.Text.UTF8Encoding($false)))
}
function Add-CgText([string]$Path, [string]$Text) {
    $dir = Split-Path -Parent $Path
    if ($dir -and -not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
    [IO.File]::AppendAllText($Path, $Text, (New-Object System.Text.UTF8Encoding($false)))
}

# Cost records, in the shape of the other folders under C:\Users\jason\.gemma-gce:
# budget.json lists runs; each run has a ledger.jsonl with start requested, machine created
# (written before the create call) and machine gone (with euros).
function Register-CgRun([string]$RecordDir, [string]$RunName, [string]$Ledger, [double]$MaxEuros) {
    if ($script:CgDryRun) { Write-Host "  (dry run) would register $RunName in $RecordDir\budget.json"; return }
    $budgetPath = Join-Path $RecordDir 'budget.json'
    $runs = @()
    if (Test-Path -LiteralPath $budgetPath) {
        $old = Get-Content -Raw -LiteralPath $budgetPath | ConvertFrom-Json
        $runs = @($old.runs | Where-Object { $_.name -ne $RunName })
    }
    $runs += [pscustomobject][ordered]@{ ledger = $Ledger; max_euros = [math]::Round($MaxEuros, 2); name = $RunName;
        registered = (Format-CgUtc (Get-CgUtc)) }
    $total = 0.0
    foreach ($r in $runs) { $total += [double]$r.max_euros }
    $doc = [ordered]@{ max_euros_total = [math]::Round($total, 2); runs = $runs }
    Write-CgText $budgetPath (($doc | ConvertTo-Json -Depth 6) + "`n")
}

function Add-CgLedger([string]$Ledger, [hashtable]$Fields) {
    $now = Get-CgUtc
    $Fields['time'] = Format-CgUtc $now
    $Fields['time_unix'] = [math]::Round((Get-CgUnix $now), 1)
    $line = ([pscustomobject]$Fields | ConvertTo-Json -Compress -Depth 5)
    if ($script:CgDryRun) { Write-Host "  (dry run) ledger: $line"; return }
    Add-CgText $Ledger ($line + "`n")
}

# Delete one VM and its boot disk, then prove it is gone. Returns $true when gone.
function Remove-CgVm([string]$Project, [string]$Zone, [string]$Name, [switch]$Owner) {
    $r = Invoke-CgGcloud $Project @('compute', 'instances', 'delete', $Name, "--zone=$Zone", '--delete-disks=all') -Paid -Owner:$Owner
    if ($script:CgDryRun) { return $true }
    $list = Invoke-CgGcloud $Project @('compute', 'instances', 'list', "--filter=name=($Name)", '--format=json') -Owner:$Owner
    if ($list.Code -ne 0) { return $false }
    $rows = @()
    if ($list.Text.Trim()) { $rows = @(Read-CgJson $list 'instance list') }
    return (@($rows | Where-Object { $_.name -eq $Name }).Count -eq 0)
}

# The reaper: delete every VM labelled purpose=community-regrade that is older than MaxAgeMinutes.
function Invoke-CgReap([string]$Project, [int]$MaxAgeMinutes = 120, [switch]$Owner) {
    $list = Invoke-CgGcloud $Project @('compute', 'instances', 'list', '--filter=labels.purpose=community-regrade',
        '--format=json') -Owner:$Owner
    if ($list.Code -ne 0) { Write-Host "  reaper: cannot list instances: $($list.Text)"; return -1 }
    $rows = @()
    if ($list.Text.Trim()) { $rows = @(Read-CgJson $list 'instance list') }
    $now = Get-CgUtc
    $removed = 0
    foreach ($vm in $rows) {
        $created = [datetime]::Parse($vm.creationTimestamp).ToUniversalTime()
        $age = ($now - $created).TotalMinutes
        if ($age -lt $MaxAgeMinutes) { continue }
        $zone = ($vm.zone -split '/')[-1]
        Write-Host ("  reaper: deleting {0} in {1}, {2:N0} minutes old" -f $vm.name, $zone, $age)
        if (Remove-CgVm $Project $zone $vm.name -Owner:$Owner) { $removed++ }
    }
    return $removed
}
