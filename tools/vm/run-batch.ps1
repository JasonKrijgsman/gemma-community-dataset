<#
.SYNOPSIS
Runs one cloud grading batch from a plan that cloudgrade.py wrote: one throwaway VM per input.

.DESCRIPTION
    powershell -NoProfile -ExecutionPolicy Bypass -File tools\vm\run-batch.ps1 -Plan PLAN.json -EuroCap 15

Cost: each VM is an e2-standard-8 with a 60 GB disk, about EUR 0.32 an hour, billed per second.
The plan gives each VM a planned time (at most 110 minutes); this script deletes the VM at that
time at the latest, and Google deletes it after 2 hours in any case (max-run-duration with
DELETE). The script refuses a plan whose estimate is above -EuroCap.

There is no network path to a VM. The work goes in as instance metadata, the VM grades it at
boot, and the results come back as guest attributes (or serial port lines), read with the
Compute API. No SSH, no SSH server, no tunnel.

Every gcloud call runs as the narrow service account in the plan (impersonation from the owner
login: short-lived tokens, no key file). -UseOwnerLogin skips that, for a project without the
service account.

Per VM it checks what Google applied (no external address, no service account, 2-hour DELETE
lifetime, Shielded VM, project SSH keys blocked) right after the create, and deletes the VM at
once when anything differs. It writes a ledger under the plan's record_dir and registers the run
in budget.json there. -DryRun prints the paid commands and runs only read-only ones.

Exit code 0 when the batch ran to the end (a VM without valid results is recorded and imported as
nothing); 1 when the plan, the credentials or the image are not right, or the script failed.
#>
param(
    [Parameter(Mandatory = $true)][string]$Plan,
    [Parameter(Mandatory = $true)][double]$EuroCap,
    [int]$Parallel = 0,
    [int]$PollSeconds = 30,
    [switch]$UseOwnerLogin,
    [switch]$DryRun
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0
. "$PSScriptRoot\common.ps1"
$script:CgDryRun = [bool]$DryRun

$running = New-Object System.Collections.ArrayList
$project = $null
$zone = $null
$ledger = $null
$rate = 0.32
$exitCode = 0

# A failed read-only check stops a real run; a dry run reports it and goes on.
function Stop-OrWarn([string]$Message) {
    if ($script:CgDryRun) { Write-Host "WARN ${script:CgStep}: $Message (dry run goes on)" -ForegroundColor Yellow }
    else { Stop-CgFail $Message }
}

function Test-Plan($P) {
    if ((Get-CgProp $P 'schema') -ne 'community-grader-plan/1') { Stop-CgFail 'not a community-grader plan' }
    foreach ($k in 'project', 'zone', 'machine_type', 'network', 'subnet', 'record_dir', 'vms', 'eur_per_hour') {
        if ($null -eq (Get-CgProp $P $k)) { Stop-CgFail "the plan has no $k" }
    }
    if ($P.project -notmatch '^[a-z][a-z0-9-]{4,28}[a-z0-9]$') { Stop-CgFail 'bad project id' }
    $sum = 0.0
    foreach ($vm in @($P.vms)) {
        if ($vm.name -notmatch '^cg-[a-z0-9-]{1,55}$') { Stop-CgFail "bad VM name $($vm.name)" }
        if ([double]$vm.minutes -gt 110 -or [double]$vm.minutes -le 0) { Stop-CgFail "VM $($vm.name) plans $($vm.minutes) minutes" }
        $total = 0
        $n = 0
        foreach ($prop in $vm.input_files.PSObject.Properties) {
            if ($prop.Name -notmatch '^cg-input-\d{1,2}$') { Stop-CgFail "bad metadata key $($prop.Name)" }
            if ($prop.Value -match ',') { Stop-CgFail 'a metadata file path holds a comma' }
            $len = (Get-Item -LiteralPath $prop.Value).Length
            if ($len -gt 200000) { Stop-CgFail "$($prop.Name) of $($vm.name) is $len bytes, above 200000" }
            $total += $len
            $n++
        }
        if ($total -gt 400000) { Stop-CgFail "the input of $($vm.name) is $total bytes, above 400000" }
        if ($n -ne [int]$vm.input_chunks) { Stop-CgFail "the input of $($vm.name) has $n of $($vm.input_chunks) parts" }
        if ($vm.input_sha256 -notmatch '^[0-9a-f]{64}$') { Stop-CgFail "bad input checksum for $($vm.name)" }
        $sum += [double]$vm.estimate_eur
    }
    return $sum
}

function Start-GradingVm($Vm, $P) {
    $start = Get-CgUtc
    $deadline = (Get-CgUnix $start) + [int]([double]$Vm.minutes * 60) - 180
    $info = Join-Path $script:runDir "$($Vm.name).info.txt"
    Write-CgText $info ("{0} {1} {2}" -f $Vm.input_chunks, $Vm.input_sha256, $deadline)
    $files = @()
    foreach ($prop in $Vm.input_files.PSObject.Properties) { $files += "$($prop.Name)=$($prop.Value)" }
    $files += "cg-input-info=$info"
    $imageArgs = @("--image-family=$($P.image_family)", "--image-project=$($P.project)")
    if (Get-CgProp $P 'image') { $imageArgs = @("--image=$($P.image)", "--image-project=$($P.project)") }
    $createArgs = @('compute', 'instances', 'create', $Vm.name, "--zone=$($P.zone)", "--machine-type=$($P.machine_type)") +
        $imageArgs + @("--boot-disk-size=$($P.boot_disk_gb)GB", '--boot-disk-type=pd-balanced', '--boot-disk-auto-delete',
        "--network=$($P.network)", "--subnet=$($P.subnet)", '--no-address', '--no-service-account', '--no-scopes',
        '--shielded-secure-boot', '--shielded-vtpm', '--shielded-integrity-monitoring',
        '--provisioning-model=STANDARD', '--max-run-duration=2h', '--instance-termination-action=DELETE',
        "--labels=purpose=community-regrade,batch=$($P.batch_id)",
        '--metadata=block-project-ssh-keys=TRUE,enable-guest-attributes=TRUE,enable-oslogin=FALSE,serial-port-enable=FALSE',
        ('--metadata-from-file=' + ($files -join ',')), '--format=json')
    $entry = "$($Vm.name)@$($P.zone)@$(Format-CgUtc $start)"
    Add-CgLedger $script:ledger @{ event = 'start requested'; name = $Vm.name; machine_type = $P.machine_type;
        provisioning_model = 'STANDARD'; euros_per_hour = $script:rate; cap_seconds = 7200;
        planned_minutes = [double]$Vm.minutes; purpose = 'community regrade'; zones = @($P.zone) }
    Add-CgLedger $script:ledger @{ event = 'machine created'; name = $Vm.name; zone = $P.zone; entry = $entry;
        euros_per_hour = $script:rate; note = 'written before the create call' }
    $r = Invoke-CgGcloud $P.project $createArgs -Paid
    $h = [pscustomobject]@{ Vm = $Vm; Start = $start; Entry = $entry; Until = $start.AddMinutes([double]$Vm.minutes);
        Saved = $false }
    if ($r.Code -ne 0) {
        Write-Host "  create of $($Vm.name) failed: $($r.Text)"
        Close-GradingVm $h 'the create was refused' $false
        return $null
    }
    if (-not $script:CgDryRun) {
        $d = Read-CgJson (Invoke-CgGcloud $P.project @('compute', 'instances', 'describe', $Vm.name, "--zone=$($P.zone)",
            '--format=json')) 'instance describe'
        $why = @()
        foreach ($nic in @($d.networkInterfaces)) { if (Get-CgProp $nic 'accessConfigs') { $why += 'it has an external address' } }
        $sas = Get-CgProp $d 'serviceAccounts'
        if ($sas -and @($sas).Count -gt 0) { $why += 'it has a service account' }
        $sched = Get-CgProp $d 'scheduling'
        $mrd = Get-CgProp $sched 'maxRunDuration'
        if (-not $mrd -or [int64](Get-CgProp $mrd 'seconds') -gt 7200) { $why += 'no 2-hour lifetime' }
        if ((Get-CgProp $sched 'instanceTerminationAction') -ne 'DELETE') { $why += 'the lifetime does not delete' }
        if (-not (Get-CgProp (Get-CgProp $d 'shieldedInstanceConfig') 'enableSecureBoot')) { $why += 'no secure boot' }
        $md = @{}
        foreach ($it in @((Get-CgProp $d 'metadata').items)) { $md[$it.key] = [string]$it.value }
        if ($md['block-project-ssh-keys'] -ne 'TRUE') { $why += 'project SSH keys are not blocked' }
        if ($md.ContainsKey('ssh-keys')) { $why += 'it carries SSH keys' }
        if ($why.Count -gt 0) {
            Write-Host "  $($Vm.name) refused: $($why -join '; ')"
            Close-GradingVm $h 'deleted at once: its settings differ from the plan' $false
            return $null
        }
    }
    Write-Host ("  started {0}: {1} item(s), until {2}" -f $Vm.name, $Vm.items, (Format-CgUtc $h.Until))
    return $h
}

function Save-Results($H, [switch]$Final) {
    if ($script:CgDryRun) { return $true }
    $name = $H.Vm.name
    $ga = Invoke-CgGcloud $script:project @('compute', 'instances', 'get-guest-attributes', $name, "--zone=$script:zone",
        '--query-path=cg/', '--format=json')
    if ($ga.Code -eq 0 -and $ga.Text.Length -le 262144 -and $ga.Text -match '"key":\s*"done"') {
        $text = $ga.Text.Substring([math]::Max(0, $ga.Text.IndexOf('[')))
        Write-CgText ($H.Vm.results + '.attributes.json') $text
        return $true
    }
    if ($Final) {
        $so = Invoke-CgGcloud $script:project @('compute', 'instances', 'get-serial-port-output', $name,
            "--zone=$script:zone", '--port=1')
        if ($so.Code -eq 0 -and $so.Text -match 'CGRESULT done ') {
            $t = $so.Text
            if ($t.Length -gt 4194304) { $t = $t.Substring($t.Length - 4194304) }
            Write-CgText ($H.Vm.results + '.serial.txt') $t
            return $true
        }
    }
    return $false
}

function Close-GradingVm($H, [string]$Why, [bool]$Delete = $true) {
    if ($Delete) {
        $gone = Remove-CgVm $script:project $script:zone $H.Vm.name
        if (-not $gone) { Write-Host "  WARNING: $($H.Vm.name) may still exist; the reaper and its 2-hour lifetime remove it" }
    }
    $end = Get-CgUtc
    $hours = ($end - $H.Start).TotalHours
    Add-CgLedger $script:ledger @{ event = 'machine gone'; name = $H.Vm.name; zone = $script:zone; entry = $H.Entry;
        hours = [math]::Round($hours, 4); euros = [math]::Round($hours * $script:rate, 4); euros_per_hour = $script:rate;
        gone = (Format-CgUtc $end); closed_by = $Why }
}

try {
    Write-CgStep 'plan'
    $P = Get-Content -Raw -LiteralPath $Plan | ConvertFrom-Json
    $sum = Test-Plan $P
    if ($sum -gt $EuroCap + 0.0001) { Stop-CgFail ("the estimate EUR {0:N2} is above the cap EUR {1:N2}; nothing started" -f $sum, $EuroCap) }
    $planCap = Get-CgProp $P 'euro_cap'
    if ($planCap -and $sum -gt [double]$planCap + 0.0001) { Stop-CgFail 'the estimate is above the cap written in the plan' }
    $project = $P.project
    $zone = $P.zone
    $rate = [double]$P.eur_per_hour
    if ($Parallel -le 0) { $Parallel = [int](Get-CgProp $P 'parallel') }
    if ($Parallel -le 0) { $Parallel = 1 }
    Write-CgPass ("{0} VM(s), estimate EUR {1:N2}, cap EUR {2:N2}, {3} at once" -f @($P.vms).Count, $sum, $EuroCap, $Parallel)

    Write-CgStep 'credentials'
    $script:CgGcloud = Find-CgGcloud
    $sa = Get-CgProp $P 'service_account'
    if ($UseOwnerLogin -or -not $sa) {
        Write-CgPass 'owner login (no impersonation)'
    } else {
        $tok = Invoke-CgNative $script:CgGcloud @('auth', 'print-access-token', "--impersonate-service-account=$sa", '--quiet')
        if ($tok.Code -ne 0) { Stop-OrWarn "cannot act as $sa (the owner login needs Service Account Token Creator on it; see tools/vm/create-project.ps1)" }
        $tok = $null
        $script:CgImpersonate = $sa
        Write-CgPass "acting as $sa"
    }

    Write-CgStep 'image'
    if (Get-CgProp $P 'image') {
        $res = Invoke-CgGcloud $project @('compute', 'images', 'describe', $P.image, '--format=json')
    } else {
        $res = Invoke-CgGcloud $project @('compute', 'images', 'describe-from-family', $P.image_family, '--format=json')
    }
    if ($res.Code -ne 0) {
        Stop-OrWarn 'no grading image found; build it with tools\vm\first-run.ps1'
    } else {
        $img = Read-CgJson $res 'image lookup'
        $labels = Get-CgProp $img 'labels'
        $want = Get-CgProp $P 'image_labels'
        foreach ($k in 'code', 'index') {
            if ($want -and (Get-CgProp $labels $k) -ne (Get-CgProp $want $k)) {
                Stop-OrWarn "image $($img.name) holds $k $(Get-CgProp $labels $k), this PC has $(Get-CgProp $want $k); rebuild it: tools\vm\first-run.ps1 -Rebuild"
            }
        }
        Write-CgPass $img.name
    }

    Write-CgStep 'reaper'
    $n = Invoke-CgReap $project 120
    if ($n -lt 0) { Stop-OrWarn 'cannot list the grading VMs' } else { Write-CgPass "$n old VM(s) removed" }

    $runName = 'batch-' + $P.batch_id
    $script:runDir = Join-Path $P.record_dir $runName
    New-Item -ItemType Directory -Force -Path $script:runDir | Out-Null
    $ledger = Join-Path $script:runDir 'ledger.jsonl'
    Register-CgRun $P.record_dir $runName $ledger $EuroCap

    Write-CgStep 'grade'
    $queue = New-Object System.Collections.Queue
    foreach ($vm in @($P.vms)) { $queue.Enqueue($vm) }
    $saved = 0
    while ($queue.Count -gt 0 -or $running.Count -gt 0) {
        while ($running.Count -lt $Parallel -and $queue.Count -gt 0) {
            $h = Start-GradingVm $queue.Dequeue() $P
            if ($h) { [void]$running.Add($h) }
        }
        if ($running.Count -eq 0) { continue }
        if (-not $script:CgDryRun) { Start-Sleep -Seconds $PollSeconds }
        foreach ($h in @($running)) {
            $late = (Get-CgUtc) -ge $h.Until
            if (Save-Results $h -Final:$late) {
                $saved++
                Close-GradingVm $h 'results read'
                [void]$running.Remove($h)
            } elseif ($late) {
                Write-Host "  $($h.Vm.name): no results by its planned time"
                Close-GradingVm $h 'planned time over without results'
                [void]$running.Remove($h)
            }
        }
    }
    Write-CgPass ("{0} of {1} VM(s) returned results" -f $saved, @($P.vms).Count)
} catch {
    Write-Host "FAIL: $($_.Exception.Message)" -ForegroundColor Red
    $exitCode = 1
} finally {
    foreach ($h in @($running)) {
        try { Close-GradingVm $h 'deleted when the script stopped' } catch { Write-Host "  cleanup of $($h.Vm.name) failed: $_" }
    }
    if ($project) {
        try { [void](Invoke-CgReap $project 120) } catch { Write-Host "  reaper failed: $_" }
    }
    $script:CgImpersonate = $null
}
exit $exitCode
