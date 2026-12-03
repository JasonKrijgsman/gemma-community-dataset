<#
.SYNOPSIS
Creates the dedicated Google Cloud project for cloud grading. Jason runs this himself, once,
after he approves the project. It prints every step before it runs any of them.

.DESCRIPTION
    powershell -NoProfile -ExecutionPolicy Bypass -File tools\vm\create-project.ps1 [-DryRun]

It creates nothing that costs money by itself: a project, a network without any route out, rules,
a DNS policy, a budget, a service account and a role. VMs, disks and images cost money; this
script makes none of them. A run that stopped half way can run again: each step checks first.

What it sets up, in order:
 1. Project gemma-grader-jk-2026, linked to your billing account (pass -BillingAccount, or the
    script uses your only open billing account and stops if there is more than one).
 2. APIs: Compute Engine, Cloud DNS, IAM, Cloud Quotas, Billing Budgets, Cloud Storage.
 3. Quotas lowered: GPUs 0, CPUs 24 (three graders at once), in-use external IP addresses 0 in
    every region. Lowering is approved at once.
 4. A budget of EUR 20 a month on this project only, with e-mail alerts at 50, 90 and 100 percent
    and at 100 percent of the forecast.
 5. Network community-grader in custom mode: one subnet (10.200.0.0/24, europe-west4, no Private
    Google Access), no route to the internet (the default route is deleted), a rule that denies
    all incoming traffic and one that denies all outgoing traffic.
 6. A DNS server policy on that network whose only name server is 10.200.0.254, an address where
    nothing listens. The VM's own resolver (the metadata server) then answers nothing, so DNS
    cannot carry data out. The grader reaches the metadata server by address.
 7. Service account community-grader-runner with a custom role that can only create, read, list
    and delete instances, read their guest attributes and serial output, and use the image and
    the subnet. The owner login may act as it (Service Account Token Creator on that account only).
    The role holds nothing for networks, routers, NAT, buckets, addresses or other accounts.

The image build is not set up here. tools\vm\first-run.ps1 adds a separate temporary build
network with Cloud NAT, a private bucket and a build account for that one build, under the
owner login, and deletes them afterwards. The grading network above never changes. Cloud NAT
needs one NAT address: if the address quota of 0 refuses it, first-run.ps1 stops before the
upload and says so; raise the quota in europe-west4 to 1 for the build and lower it again after.
Grading VMs still cannot get an address: they are created with --no-address and the runner role
cannot attach one.

Credentials, the trade-off. Automation runs as the service account through impersonation: gcloud
mints a token that lasts one hour from the owner login, for each call. No JSON key is created, so
no second long-lived secret sits on disk. The owner login's own refresh token (in gcloud's
credential store under %APPDATA%\gcloud) stays the weak point: whoever holds the PC account can
use it. A JSON key for the service account would remove the owner token from the daily path but
add a key that never expires unless rotated; Workload Identity Federation needs an outside
identity provider this PC does not have. Revoke the owner session with `gcloud auth revoke` if
the PC is ever lost.
#>
param(
    [string]$Project = 'gemma-grader-jk-2026',
    [string]$BillingAccount = '',
    [string]$Region = 'europe-west4',
    [string]$Owner = '',
    [int]$BudgetEuros = 20,
    [switch]$DryRun,
    # -Yes stands in for typing yes at the prompt, for a run the owner asked for in words.
    [switch]$Yes
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0
. "$PSScriptRoot\common.ps1"
$script:CgDryRun = [bool]$DryRun

# The billing account is never written into this public file: take it from the command line,
# or use the one open billing account this login can see.
if (-not $BillingAccount) {
    $gcloudExe = 'C:\Users\jason\AppData\Local\Google\Cloud SDK\google-cloud-sdk\bin\gcloud.cmd'
    if (-not (Test-Path $gcloudExe)) { $gcloudExe = 'gcloud' }
    $open = @(& $gcloudExe billing accounts list --filter='open=true' --format='value(name)' 2>$null |
              Where-Object { $_ })
    if ($open.Count -ne 1) {
        throw "Found $($open.Count) open billing accounts. Pass -BillingAccount <id> to choose one."
    }
    $BillingAccount = ($open[0] -replace '^billingAccounts/', '')
}

$Network = 'community-grader'
$Subnet = 'community-grader-ew4'
$Range = '10.200.0.0/24'
$DeadDns = '10.200.0.254'
$Sa = "community-grader-runner@$Project.iam.gserviceaccount.com"
$RoleId = 'communityGraderRunner'
$Permissions = @(
    'compute.instances.create', 'compute.instances.delete', 'compute.instances.get', 'compute.instances.list',
    'compute.instances.getGuestAttributes', 'compute.instances.getSerialPortOutput',
    'compute.instances.setMetadata', 'compute.instances.setLabels', 'compute.disks.create',
    'compute.images.get', 'compute.images.getFromFamily', 'compute.images.useReadOnly',
    'compute.subnetworks.use', 'compute.zoneOperations.get', 'compute.zoneOperations.list',
    'compute.zones.get', 'compute.projects.get')

function Invoke-Step([string]$Name, [scriptblock]$Check, [scriptblock]$Do) {
    Write-CgStep $Name
    if (& $Check) { Write-CgPass 'already there'; return }
    & $Do
    Write-CgPass
}

# Not named Gc: that is a built-in alias (Get-Content) and would run instead of the function.
function Invoke-ProjectGcloud([string[]]$Arguments, [switch]$Paid) { return Invoke-CgGcloud $Project $Arguments -Paid:$Paid -Owner }
function Must($Result, [string]$What) { if ($Result.Code -ne 0) { Stop-CgFail "$What failed: $($Result.Text)" } }

function Set-Quota([string]$QuotaId, [string]$Value, [string]$RegionName = '') {
    $prefId = ('cg-' + $QuotaId.ToLower() + $(if ($RegionName) { '-' + $RegionName } else { '' })) -replace '[^a-z0-9-]', '-'
    if ($prefId.Length -gt 63) { $prefId = $prefId.Substring(0, 63) }
    $body = @{ service = 'compute.googleapis.com'; quotaId = $QuotaId; quotaConfig = @{ preferredValue = $Value };
        justification = 'Community grader: lower limits on purpose (no GPUs, no external addresses).' }
    if ($RegionName) { $body.dimensions = @{ region = $RegionName } }
    # Google refuses a decrease of more than 10 percent, or below current usage, unless the request
    # names these safety checks (a new project starts at thousands of CPUs and GPUs).
    $url = "https://cloudquotas.googleapis.com/v1/projects/$Project/locations/global/quotaPreferences?quotaPreferenceId=$prefId" +
           '&ignoreSafetyChecks=QUOTA_DECREASE_BELOW_USAGE&ignoreSafetyChecks=QUOTA_DECREASE_PERCENTAGE_TOO_HIGH'
    if ($script:CgDryRun) { Write-Host "  (dry run) POST $url  $($body | ConvertTo-Json -Compress -Depth 4)"; return }
    $tok = Invoke-CgNative $script:CgGcloud @('auth', 'print-access-token', '--quiet')
    if ($tok.Code -ne 0) { Stop-CgFail 'no access token from the owner login' }
    $headers = @{ Authorization = 'Bearer ' + ($tok.Text -split "`n")[-1].Trim(); 'x-goog-user-project' = $Project }
    $tok = $null
    try {
        Invoke-RestMethod -Method Post -Uri $url -Headers $headers -ContentType 'application/json' `
            -Body ($body | ConvertTo-Json -Depth 4) | Out-Null
    } catch {
        # Windows PowerShell 5.1 leaves the response body out of ErrorDetails: read it from the stream.
        $detail = if ($_.ErrorDetails -and $_.ErrorDetails.Message) { $_.ErrorDetails.Message } else { "$_" }
        $resp = $_.Exception.Response
        if ($resp) {
            try { $detail = (New-Object IO.StreamReader($resp.GetResponseStream())).ReadToEnd() } catch { }
        }
        # Google answers an existing preference with HTTP 400 "... already exist for container ..."
        if ($detail -notmatch 'ALREADY_EXISTS|already exist') {
            Stop-CgFail ("quota $QuotaId $RegionName refused: " + $detail.Substring(0, [Math]::Min(500, $detail.Length)))
        }
    } finally { $headers = $null }
}

try {
    Write-CgStep 'gcloud and the owner login'
    $script:CgGcloud = Find-CgGcloud
    if (-not $Owner) {
        $acct = Invoke-CgNative $script:CgGcloud @('config', 'get', 'account')
        $Owner = ($acct.Text -split "`n")[-1].Trim()
    }
    if ($Owner -notmatch '^[^@\s]+@[^@\s]+$') { Stop-CgFail 'no active gcloud account; run gcloud auth login' }
    Write-CgPass $Owner

    Write-Host ''
    Write-Host "This creates project $Project for $Owner, linked to billing account $BillingAccount, and in it:"
    Write-Host "  APIs (compute, dns, iam, cloudquotas, billingbudgets, storage); quotas GPUs 0, CPUs 24, external IPs 0;"
    Write-Host "  a EUR $BudgetEuros monthly budget with alerts; network $Network ($Range in $Region) with no route out,"
    Write-Host "  deny-all rules both ways and a dead DNS server ($DeadDns); service account $Sa with role $RoleId."
    Write-Host 'Nothing here bills by itself. Each step prints its command as it runs.'
    if (-not $script:CgDryRun -and -not $Yes) {
        $answer = Read-Host 'Type yes to go on'
        if ($answer -cne 'yes') { Stop-CgFail 'stopped: you did not type yes; nothing was created' }
    }

    # Case-sensitive and exit-code checked: an error text such as "...the active account..." once
    # passed a case-insensitive -match 'ACTIVE' and skipped the create (3 Dec 2026).
    $projectActive = {
        $d = Invoke-ProjectGcloud @('projects', 'describe', $Project, '--format=value(lifecycleState)')
        ($d.Code -eq 0) -and ($d.Text.Trim() -ceq 'ACTIVE')
    }
    Invoke-Step "1a project $Project" $projectActive {
        $r = Invoke-CgNative $script:CgGcloud @('projects', 'create', $Project, '--name=Community grader', '--quiet') -Paid
        if ($r.Code -ne 0) {
            Stop-CgFail ("project create failed. If the name is taken by someone else, run again with " +
                         "-Project <another-unique-id>. gcloud said: $($r.Text)")
        }
        if (-not $script:CgDryRun) {
            $ok = $false
            foreach ($i in 1..12) { if (& $projectActive) { $ok = $true; break }; Start-Sleep -Seconds 5 }
            if (-not $ok) { Stop-CgFail "project $Project was not reported ACTIVE within 60 seconds" }
        }
    }
    Invoke-Step '1b billing link' {
        $d = Invoke-ProjectGcloud @('billing', 'projects', 'describe', $Project, '--format=value(billingAccountName)')
        ($d.Code -eq 0) -and ($d.Text -cmatch [regex]::Escape($BillingAccount))
    } {
        # A brand-new project can take a little while to become visible to the billing API.
        $r = $null
        foreach ($i in 1..6) {
            $r = Invoke-CgNative $script:CgGcloud @('billing', 'projects', 'link', $Project, "--billing-account=$BillingAccount", '--quiet') -Paid
            if ($r.Code -eq 0) { break }
            Start-Sleep -Seconds 10
        }
        Must $r 'billing link'
    }
    Invoke-Step '2 APIs' { $false } {
        Must (Invoke-ProjectGcloud @('services', 'enable', 'compute.googleapis.com', 'dns.googleapis.com', 'iam.googleapis.com',
            'cloudquotas.googleapis.com', 'billingbudgets.googleapis.com', 'storage.googleapis.com') -Paid) 'services enable'
    }

    Invoke-Step '3 quotas: GPUs 0, CPUs 24, external IP addresses 0 in every region' { $false } {
        Set-Quota 'GPUS-ALL-REGIONS-per-project' '0'
        Set-Quota 'CPUS-ALL-REGIONS-per-project' '24'
        $regions = @('europe-west4')
        if (-not $script:CgDryRun) {
            $regions = @((Invoke-ProjectGcloud @('compute', 'regions', 'list', '--format=value(name)')).Text -split "`n" | Where-Object { $_ -match '^[a-z]+-[a-z]+\d+$' })
        }
        foreach ($rg in $regions) { Set-Quota 'IN-USE-ADDRESSES-per-project-region' '0' $rg }
    }

    Invoke-Step "4 budget EUR $BudgetEuros a month with alerts" {
        $b = Invoke-CgNative $script:CgGcloud @('billing', 'budgets', 'list', "--billing-account=$BillingAccount",
            '--format=value(displayName)', "--billing-project=$Project", '--quiet')
        ($b.Code -eq 0) -and (@($b.Text -split "`n" | Where-Object { $_.Trim() -ceq 'community-grader' }).Count -gt 0)
    } {
        Must (Invoke-CgNative $script:CgGcloud @('billing', 'budgets', 'create', "--billing-account=$BillingAccount",
            '--display-name=community-grader', "--budget-amount=$BudgetEuros.00EUR", "--filter-projects=projects/$Project",
            '--threshold-rule=percent=0.5', '--threshold-rule=percent=0.9', '--threshold-rule=percent=1.0',
            '--threshold-rule=percent=1.0,basis=forecasted-spend', "--billing-project=$Project", '--quiet') -Paid) 'budget create'
    }

    Invoke-Step "5a network $Network (custom mode)" { (Invoke-ProjectGcloud @('compute', 'networks', 'describe', $Network, '--format=value(name)')).Code -eq 0 } {
        Must (Invoke-ProjectGcloud @('compute', 'networks', 'create', $Network, '--subnet-mode=custom', '--bgp-routing-mode=regional') -Paid) 'network create'
    }
    Invoke-Step "5b subnet $Subnet" { (Invoke-ProjectGcloud @('compute', 'networks', 'subnets', 'describe', $Subnet, "--region=$Region", '--format=value(name)')).Code -eq 0 } {
        Must (Invoke-ProjectGcloud @('compute', 'networks', 'subnets', 'create', $Subnet, "--network=$Network", "--region=$Region",
            "--range=$Range", '--no-enable-private-ip-google-access') -Paid) 'subnet create'
    }
    Invoke-Step '5c no route to the internet' {
        if ($script:CgDryRun) { return $false }
        $rl = Invoke-ProjectGcloud @('compute', 'routes', 'list', "--filter=network~/$Network`$ AND destRange=0.0.0.0/0", '--format=value(name)')
        if ($rl.Code -ne 0) { Stop-CgFail "could not list routes: $($rl.Text)" }
        -not ($rl.Text -split "`n" | ForEach-Object { $_.Trim() } | Where-Object { $_ -cmatch '^[a-z][a-z0-9-]{0,62}$' })
    } {
        $names = @()
        if (-not $script:CgDryRun) {
            $rl = Invoke-ProjectGcloud @('compute', 'routes', 'list', "--filter=network~/$Network`$ AND destRange=0.0.0.0/0", '--format=value(name)')
            if ($rl.Code -ne 0) { Stop-CgFail "could not list routes: $($rl.Text)" }
            # Route names are lower-case letters, digits and dashes; anything else is not a route name.
            $names = @($rl.Text -split "`n" | ForEach-Object { $_.Trim() } | Where-Object { $_ -cmatch '^[a-z][a-z0-9-]{0,62}$' })
        }
        foreach ($n in $names) { Must (Invoke-ProjectGcloud @('compute', 'routes', 'delete', $n.Trim()) -Paid) "route delete $n" }
    }
    # Enabling Compute Engine creates a "default" network with rules open to the whole internet
    # (SSH, RDP, ICMP) and a route out. Nothing here uses it: delete it while no VM exists.
    Invoke-Step '5x delete the default network and its open rules' {
        if ($script:CgDryRun) { return $false }
        (Invoke-ProjectGcloud @('compute', 'networks', 'describe', 'default', '--format=value(name)')).Code -ne 0
    } {
        $vms = Invoke-ProjectGcloud @('compute', 'instances', 'list', '--format=value(name)')
        # "Listed 0 items." arrives on stderr inside Text: only instance-name lines count.
        if ($vms.Code -ne 0 -or ($vms.Text -split "`n" | ForEach-Object { $_.Trim() } | Where-Object { $_ -cmatch '^[a-z][a-z0-9-]{0,62}$' })) {
            Stop-CgFail 'instances exist or could not be listed; not deleting the default network'
        }
        $rl = Invoke-ProjectGcloud @('compute', 'firewall-rules', 'list', '--filter=network~/default$', '--format=value(name)')
        if ($rl.Code -ne 0) { Stop-CgFail "could not list default rules: $($rl.Text)" }
        foreach ($r in @($rl.Text -split "`n" | ForEach-Object { $_.Trim() } | Where-Object { $_ -cmatch '^[a-z][a-z0-9-]{0,62}$' })) {
            Must (Invoke-ProjectGcloud @('compute', 'firewall-rules', 'delete', $r) -Paid) "delete rule $r"
        }
        Must (Invoke-ProjectGcloud @('compute', 'networks', 'delete', 'default') -Paid) 'delete default network'
    }
    Invoke-Step '5d deny all incoming traffic' { (Invoke-ProjectGcloud @('compute', 'firewall-rules', 'describe', 'cg-deny-all-ingress', '--format=value(name)')).Code -eq 0 } {
        Must (Invoke-ProjectGcloud @('compute', 'firewall-rules', 'create', 'cg-deny-all-ingress', "--network=$Network", '--direction=INGRESS',
            '--action=DENY', '--rules=all', '--source-ranges=0.0.0.0/0', '--priority=0') -Paid) 'ingress rule'
    }
    Invoke-Step '5e deny all outgoing traffic' { (Invoke-ProjectGcloud @('compute', 'firewall-rules', 'describe', 'cg-deny-all-egress', '--format=value(name)')).Code -eq 0 } {
        Must (Invoke-ProjectGcloud @('compute', 'firewall-rules', 'create', 'cg-deny-all-egress', "--network=$Network", '--direction=EGRESS',
            '--action=DENY', '--rules=all', '--destination-ranges=0.0.0.0/0', '--priority=0') -Paid) 'egress rule'
    }
    Invoke-Step "6 dead DNS server policy ($DeadDns)" { (Invoke-ProjectGcloud @('dns', 'policies', 'describe', 'community-grader-dead-dns', '--format=value(name)')).Code -eq 0 } {
        Must (Invoke-ProjectGcloud @('dns', 'policies', 'create', 'community-grader-dead-dns', "--networks=$Network",
            "--private-alternative-name-servers=$DeadDns",
            '--description=Grading VMs get no DNS: the only name server is an unused private address') -Paid) 'DNS policy'
    }

    Invoke-Step "7a role $RoleId" { (Invoke-ProjectGcloud @('iam', 'roles', 'describe', $RoleId, "--project=$Project", '--format=value(name)')).Code -eq 0 } {
        Must (Invoke-ProjectGcloud @('iam', 'roles', 'create', $RoleId, "--project=$Project", '--title=Community grader runner',
            '--description=Create, read and delete grading VMs and read their results; nothing else',
            ('--permissions=' + ($Permissions -join ',')), '--stage=GA') -Paid) 'role create'
    }
    Invoke-Step "7b service account $Sa" { (Invoke-ProjectGcloud @('iam', 'service-accounts', 'describe', $Sa, '--format=value(email)')).Code -eq 0 } {
        Must (Invoke-ProjectGcloud @('iam', 'service-accounts', 'create', 'community-grader-runner', '--display-name=Community grader runner') -Paid) 'service account'
    }
    Invoke-Step '7c the role on this project for the service account' { $false } {
        Must (Invoke-ProjectGcloud @('projects', 'add-iam-policy-binding', $Project, "--member=serviceAccount:$Sa",
            "--role=projects/$Project/roles/$RoleId", '--condition=None') -Paid) 'role binding'
    }
    Invoke-Step "7d $Owner may act as the service account (short-lived tokens, no key)" { $false } {
        Must (Invoke-ProjectGcloud @('iam', 'service-accounts', 'add-iam-policy-binding', $Sa, "--member=user:$Owner",
            '--role=roles/iam.serviceAccountTokenCreator') -Paid) 'token creator binding'
    }

    Write-CgStep 'check'
    if (-not $script:CgDryRun) {
        $q = Read-CgJson (Invoke-ProjectGcloud @('compute', 'project-info', 'describe', '--format=json')) 'project quotas'
        foreach ($m in 'GPUS_ALL_REGIONS', 'CPUS_ALL_REGIONS') {
            $row = @($q.quotas | Where-Object { $_.metric -eq $m })
            if ($row.Count) { Write-Host "  $m limit $($row[0].limit)" }
        }
        $rq = Read-CgJson (Invoke-ProjectGcloud @('compute', 'regions', 'describe', $Region, '--format=json')) 'region quotas'
        $ip = @($rq.quotas | Where-Object { $_.metric -eq 'IN_USE_ADDRESSES' })
        if ($ip.Count) { Write-Host "  IN_USE_ADDRESSES in $Region limit $($ip[0].limit) (quota changes can take a few minutes)" }
    }
    Write-CgPass "project $Project is ready; next: tools\vm\first-run.ps1"
    exit 0
} catch {
    Write-Host "FAIL: $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}
