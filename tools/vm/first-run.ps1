<#
.SYNOPSIS
First run of cloud grading: build the grading image, grade the curator's own test batch in the
cloud, prove the VM's isolation, delete every VM and temporary resource, and write the cost record.

.DESCRIPTION
Run from the repository, in Windows PowerShell:
    powershell -NoProfile -ExecutionPolicy Bypass -File tools\vm\first-run.ps1
It needs the dedicated project first: tools\vm\create-project.ps1 (Jason's step). It asks no
questions; -DryRun prints every paid command and runs only free, read-only steps. Safe to run
twice: an image with the same grader code and competition index is reused (-Rebuild forces a
new one), and everything it creates is deleted in a finally block and checked to be gone.

Who acts. The image build runs under the owner login, during this script only. The narrow runner
service account gets no rights on the build network, the bucket or the build account; it is used
only for the test batch, exactly as for the weekly batches.

How the image is built, in the grading project itself. The grading network stays as
create-project.ps1 made it. For this one build the script adds a separate temporary network
(cg-build-net) with Cloud NAT, so the build VM reaches the package servers without an external
address (the project's external IP quota stays 0). The build needs no SSH at all: the inputs
(the curator's own grader code, grading images and competition data, about 23 GB) are streamed
from WSL into a temporary private bucket, the build VM reads them with a read-only token of a
temporary build account, runs tools/vm/build-image.sh at boot, reports each step in guest
attributes, removes its SSH server and powers off. The image is made from its disk. Then the VM,
NAT, router, network, bucket and build account are deleted and checked.

Expected cost per step. One e2-standard-8 VM with a 60 GB disk costs about EUR 0.32 an hour,
billed per second.
  0  preflight: read-only checks of the project, billing, WSL and the service account.  EUR 0
  a  temporary build network, router and Cloud NAT (deleted in step f). NAT: about
     USD 0.0014 an hour plus USD 0.045 per GB of packages (about 1 GB).    under EUR 0.10
  b  upload of about 23 GB into a temporary bucket at this PC's upload speed (no VM
     runs meanwhile); bucket storage for a few hours.                       under EUR 0.05
     Build VM: install, download from the bucket, checks and a gVisor self-test,
     30 to 60 minutes; Google deletes it after 6 hours at the latest.  about EUR 0.15 to 0.35,
                                                                          at most EUR 2.00
     The image itself: about EUR 0.05 per GB a month, so about EUR 1 to 2 a month for a
     25 to 35 GB image. It is kept; it is what the weekly batches use.
  c  test batch: one grading VM with the curator's own competition attempts, about
     15 minutes; Google deletes it after 2 hours at the latest.         about EUR 0.10,
                                                                          at most EUR 0.65
  d  agreement with the recorded grades, e  isolation probe, f  cleanup,
     g  cost record.                                                                  EUR 0
  Whole run: at most about EUR 2.80 plus the first month of image storage (about EUR 2):
  under EUR 10.

Scope of the test batch: grading VMs grade competition tasks only in this version, so the test
batch is the 6 competition attempts of the 26-attempt validation set in
/root/gemma-agent/community-regrade-test/. Expected: 5 of 6 agree with the recorded grades (the
known swegemma 0.2.7 against 0.2.11 change on requests_7315, as on Kernreactor) and 6 of 6 with
the Kernreactor regrade of 3 December 2026.
#>
param(
    [string]$Project = 'gemma-grader-jk-2026',
    [string]$Zone = 'europe-west4-a',
    [string]$ServiceAccount = '',
    [string]$RecordDir = (Join-Path $env:USERPROFILE '.gemma-gce\community-regrade'),
    [switch]$Rebuild,
    [switch]$SkipTest,
    [switch]$DryRun
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0
. "$PSScriptRoot\common.ps1"
$script:CgDryRun = [bool]$DryRun

$Distro = 'Ubuntu-24.04'
$Repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$Date = (Get-CgUtc).ToString('yyyyMMdd')
$Family = 'community-grader'
$ImageName = "community-grader-$Date"
$BuildName = "community-grader-build-$Date"
$BuildNet = 'cg-build-net'
$BuildSubnet = 'cg-build-ew4'
$Router = 'cg-build-router'
$Nat = 'cg-build-nat'
$BuildSa = "cg-image-build@$Project.iam.gserviceaccount.com"
$Bucket = ("$Project-cg-build-" + [guid]::NewGuid().ToString('N').Substring(0, 6)).ToLower()
$Region = ($Zone -replace '-[a-z]$', '')
$Rate = 0.32
$TestDir = '/root/gemma-agent/community-regrade-test'
if (-not $ServiceAccount) { $ServiceAccount = "community-grader-runner@$Project.iam.gserviceaccount.com" }
$RunDir = Join-Path $RecordDir "first-run-$Date"
$Work = Join-Path $RunDir 'work'
$Ledger = Join-Path $RunDir 'ledger.jsonl'
$costs = [ordered]@{}
$made = @{}          # temporary build resources this run created, for the cleanup
$buildCreated = $null
$failed = $false

function Invoke-Wsl([string[]]$Arguments) { return Invoke-CgNative 'wsl.exe' (@('-d', $Distro, '-e') + $Arguments) }
function ConvertTo-WslPath([string]$Path) {
    $r = Invoke-Wsl @('wslpath', '-u', $Path)
    if ($r.Code -ne 0) { Stop-CgFail "WSL cannot see $Path" }
    return ($r.Text -split "`n")[-1].Trim()
}
function Invoke-Owner([string[]]$Arguments, [switch]$Paid) { return Invoke-CgGcloud $Project $Arguments -Paid:$Paid -Owner }
function Test-Ok([string[]]$Arguments) { return ((Invoke-Owner $Arguments).Code -eq 0) }
function Assert-Ok($Result, [string]$What) { if ($Result.Code -ne 0) { Stop-CgFail "$What failed: $($Result.Text)" } }
function Warn-Or-Fail([string]$Message) {
    if ($script:CgDryRun) { Write-Host "WARN ${script:CgStep}: $Message (dry run goes on)" -ForegroundColor Yellow }
    else { Stop-CgFail $Message }
}
# Stream one WSL output into a bucket object through a cmd.exe pipe: cmd pipes carry bytes
# unchanged (a PowerShell pipe would re-encode them), and no large temporary file is written.
function Send-Stream([string]$Sub, [string]$Object) {
    $cmdFile = Join-Path $Work "upload-$Object.cmd"
    $line = "wsl.exe -d $Distro -e bash $script:repoWsl/tools/vm/push-image-data.sh $Sub $script:stageWsl"
    if ($Sub -eq 'stream-code') { $line += " $script:repoWsl" }
    $line += " | `"$script:CgGcloud`" storage cp - gs://$Bucket/$Object --project=$Project --quiet"
    Write-CgText $cmdFile ("@echo off`r`n$line`r`nexit /b %ERRORLEVEL%`r`n")
    if ($script:CgDryRun) { Write-Host "  (dry run) cmd /c $line"; return }
    $r = Invoke-CgNative 'cmd.exe' @('/d', '/c', $cmdFile)
    Remove-Item -LiteralPath $cmdFile -Force -ErrorAction SilentlyContinue
    if ($r.Code -ne 0) { Stop-CgFail "upload of $Object failed: $(($r.Text -split "`n")[-3..-1] -join ' ')" }
    $size = (Invoke-Owner @('storage', 'objects', 'describe', "gs://$Bucket/$Object", '--format=value(size)')).Text.Trim()
    Write-Host "  uploaded $Object ($size bytes)"
}

try {
    New-Item -ItemType Directory -Force -Path $Work | Out-Null
    Register-CgRun $RecordDir "first-run-$Date" $Ledger 10.0

    # ------------------------------------------------------------------ 0 preflight (free)
    Write-CgStep '0 preflight: gcloud and the owner login'
    $script:CgGcloud = Find-CgGcloud
    $acct = (Invoke-CgNative $script:CgGcloud @('config', 'get', 'account')).Text
    $owner = ($acct -split "`n")[-1].Trim()
    if ($owner -notmatch '@') { Stop-CgFail 'no active gcloud account' }
    Write-CgPass "$owner (the image build runs under this login; the runner account gets no build rights)"

    Write-CgStep '0 preflight: WSL, Docker and the grading data'
    $script:repoWsl = ConvertTo-WslPath $Repo
    $recordWsl = ConvertTo-WslPath $RecordDir
    $workWsl = ConvertTo-WslPath $Work
    foreach ($c in @(@('test', '-f', "$TestDir/queue.jsonl"), @('test', '-f', "$TestDir/recorded.jsonl"),
                     @('test', '-f', '/root/gemma-agent/data/gemma-4-developer-agent/tasks.jsonl'),
                     @('docker', 'info', '--format', '{{.ServerVersion}}'))) {
        $r = Invoke-Wsl $c
        if ($r.Code -ne 0) { Stop-CgFail "WSL check failed: $($c -join ' ')" }
    }
    Write-CgPass "repository at $script:repoWsl"

    Write-CgStep "0 preflight: grading project $Project"
    if (-not (Test-Ok @('projects', 'describe', $Project, '--format=value(projectId)'))) {
        Warn-Or-Fail "project $Project does not exist; Jason creates it with tools\vm\create-project.ps1"
    } else {
        $bill = Invoke-CgNative $script:CgGcloud @('billing', 'projects', 'describe', $Project, '--format=value(billingEnabled)', '--quiet')
        if ($bill.Code -ne 0 -or $bill.Text -notmatch 'True') { Warn-Or-Fail "billing is not enabled on $Project" }
        $net = Invoke-Owner @('compute', 'networks', 'describe', 'community-grader', '--format=value(x_gcloud_subnet_mode)')
        if ($net.Code -ne 0 -or $net.Text -notmatch 'CUSTOM') { Warn-Or-Fail 'network community-grader (custom mode) is missing' }
        foreach ($rule in 'cg-deny-all-ingress', 'cg-deny-all-egress') {
            $fw = Invoke-Owner @('compute', 'firewall-rules', 'describe', $rule, '--format=value(denied[].IPProtocol,disabled)')
            if ($fw.Code -ne 0 -or $fw.Text -notmatch 'all' -or $fw.Text -match 'True') { Warn-Or-Fail "firewall rule $rule is missing or off" }
        }
        $routes = Invoke-Owner @('compute', 'routes', 'list', '--filter=network~/community-grader$ AND destRange=0.0.0.0/0', '--format=value(name)')
        if ($routes.Code -ne 0 -or $routes.Text -match '\S') { Warn-Or-Fail 'the grading network still has a route to the internet' }
        $dns = Invoke-Owner @('dns', 'policies', 'describe', 'community-grader-dead-dns', '--format=json')
        if ($dns.Code -ne 0 -or $dns.Text -notmatch 'alternativeNameServerConfig') { Warn-Or-Fail 'the dead DNS server policy is missing' }
        $tok = Invoke-CgNative $script:CgGcloud @('auth', 'print-access-token', "--impersonate-service-account=$ServiceAccount", '--quiet')
        if ($tok.Code -ne 0) { Warn-Or-Fail "the owner login cannot act as $ServiceAccount" }
        $tok = $null
    }
    Write-CgPass 'billing, grading network, rules, DNS policy and runner account checked'

    # ------------------------------------------------------------------ b index and image check
    Write-CgStep 'b index of gradable competition tasks (WSL, read only)'
    $stageWin = Join-Path $Work 'index'
    New-Item -ItemType Directory -Force -Path $stageWin | Out-Null
    $script:stageWsl = "$workWsl/index"
    $r = Invoke-Wsl @('python3', '-I', '-B', "$script:repoWsl/tools/vm/grader_vm.py", 'make-index', '--out-dir', $script:stageWsl)
    if ($r.Code -ne 0) { Stop-CgFail "make-index failed: $($r.Text)" }
    Write-Host "  $($r.Text)"
    $index = Get-Content -Raw -LiteralPath (Join-Path $stageWin 'competition-index.json') | ConvertFrom-Json
    $idx12 = $index.sha256.Substring(0, 12)
    $fp = Invoke-Wsl @('python3', '-I', '-B', "$script:repoWsl/cloudgrade.py", 'fingerprint')
    if ($fp.Code -ne 0) { Stop-CgFail 'cannot compute the grader fingerprint' }
    $code12 = ($fp.Text -split "`n")[-1].Trim()
    Write-CgPass "$(@($index.tasks).Count) gradable tasks, index $idx12, grader code $code12"

    Write-CgStep 'b image'
    $image = $null
    if (-not $Rebuild -and (Test-Ok @('projects', 'describe', $Project, '--format=value(projectId)'))) {
        $found = Invoke-Owner @('compute', 'images', 'list', '--no-standard-images',
            "--filter=family=$Family AND labels.code=$code12 AND labels.index=$idx12", '--format=value(name)')
        # gcloud writes notes such as "Listed 0 items." to stderr, which Invoke-CgNative merges into
        # Text: only lines shaped like an image name count.
        if ($found.Code -eq 0) {
            $names = @(($found.Text -split "`n") | ForEach-Object { $_.Trim() } | Where-Object { $_ -cmatch '^[a-z]([-a-z0-9]{0,61}[a-z0-9])?$' })
            if ($names.Count -gt 0) { $image = $names[0] }
        }
    }
    if ($image) {
        Write-CgPass "reusing $image (same grader code and index)"
    } else {
        Write-Host "  building $ImageName (no image with grader $code12 and index $idx12)"

        Write-CgStep 'b checksums of every file to upload (WSL, read only)'
        if ($script:CgDryRun) { Write-Host "  (dry run) push-image-data.sh manifest" }
        else {
            $r = Invoke-Wsl @('bash', "$script:repoWsl/tools/vm/push-image-data.sh", 'manifest', $script:stageWsl)
            if ($r.Code -ne 0) { Stop-CgFail "manifest failed: $($r.Text)" }
            Write-Host "  $(($r.Text -split "`n")[-1])"
        }
        Write-CgPass

        # Cloud NAT needs one external address, and create-project.ps1 set the address quota to 0
        # everywhere. Raise it to 1 in this region for the build only; step f lowers it to 0 again,
        # also after a failure.
        function Set-CgAddressQuota([string]$Value) {
            $prefId = "cg-in-use-addresses-per-project-region-$Region"
            $url = "https://cloudquotas.googleapis.com/v1/projects/$Project/locations/global/quotaPreferences/$prefId" +
                   '?updateMask=quotaConfig.preferredValue&ignoreSafetyChecks=QUOTA_DECREASE_BELOW_USAGE' +
                   '&ignoreSafetyChecks=QUOTA_DECREASE_PERCENTAGE_TOO_HIGH'
            $body = @{ service = 'compute.googleapis.com'; quotaId = 'IN-USE-ADDRESSES-per-project-region';
                       dimensions = @{ region = $Region }; quotaConfig = @{ preferredValue = $Value } } | ConvertTo-Json -Depth 4
            if ($script:CgDryRun) { Write-Host "  (dry run) PATCH $prefId preferred $Value"; return $true }
            $tok = Invoke-CgNative $script:CgGcloud @('auth', 'print-access-token', '--quiet')
            if ($tok.Code -ne 0) { return $false }
            $h = @{ Authorization = 'Bearer ' + ($tok.Text -split "`n")[-1].Trim(); 'x-goog-user-project' = $Project }
            $tok = $null
            try {
                Invoke-RestMethod -Method Patch -Uri $url -Headers $h -ContentType 'application/json' -Body $body | Out-Null
                foreach ($i in 1..30) {
                    $p = Invoke-RestMethod -Uri ($url -replace '\?.*$', '') -Headers $h
                    if ("$($p.quotaConfig.grantedValue)" -eq $Value -or ($Value -eq '0' -and -not "$($p.quotaConfig.grantedValue)")) { return $true }
                    Start-Sleep -Seconds 10
                }
                return $false
            } catch {
                $d = "$_"; $resp = $_.Exception.Response
                if ($resp) { try { $d = (New-Object IO.StreamReader($resp.GetResponseStream())).ReadToEnd() } catch { } }
                Write-Host "  address quota change to $Value refused: $($d.Substring(0, [Math]::Min(400, $d.Length)))" -ForegroundColor Red
                return $false
            } finally { $h = $null }
        }
        Write-CgStep "address quota in $Region to 1 for the build NAT (back to 0 in step f)"
        $made.addrquota = $true
        if (-not (Set-CgAddressQuota '1')) { Stop-CgFail "Google did not grant 1 external address in $Region within 5 minutes" }
        Write-CgPass

        # First the network, so a refused NAT stops the run before the long upload.
        Write-CgStep 'a temporary build network with Cloud NAT (no external address, no SSH)'
        $made.network = $true
        Assert-Ok (Invoke-Owner @('compute', 'networks', 'create', $BuildNet, '--subnet-mode=custom') -Paid) 'build network'
        Assert-Ok (Invoke-Owner @('compute', 'networks', 'subnets', 'create', $BuildSubnet, "--network=$BuildNet",
            "--region=$Region", '--range=10.201.0.0/24', '--enable-private-ip-google-access') -Paid) 'build subnet'
        $made.router = $true
        Assert-Ok (Invoke-Owner @('compute', 'routers', 'create', $Router, "--network=$BuildNet", "--region=$Region") -Paid) 'router'
        $r = Invoke-Owner @('compute', 'routers', 'nats', 'create', $Nat, "--router=$Router", "--region=$Region",
            '--auto-allocate-nat-external-ips', '--nat-all-subnet-ip-ranges') -Paid
        if ($r.Code -ne 0) {
            if ($r.Text -match 'QUOTA|quota') {
                Stop-CgFail ("Cloud NAT needs one NAT address and the address quota refused it. Raise " +
                    "IN_USE_ADDRESSES in $Region to 1 for the build, run again, then lower it to 0: $($r.Text)")
            }
            Stop-CgFail "Cloud NAT failed: $($r.Text)"
        }
        Write-CgPass "network $BuildNet with Cloud NAT; no firewall rule lets anything in"

        Write-CgStep "b temporary bucket gs://$Bucket and build account (owner login)"
        Assert-Ok (Invoke-Owner @('services', 'enable', 'storage.googleapis.com') -Paid) 'storage API'
        $made.bucket = $true
        Assert-Ok (Invoke-Owner @('storage', 'buckets', 'create', "gs://$Bucket", "--location=$Region",
            '--uniform-bucket-level-access', '--public-access-prevention') -Paid) 'bucket create'
        $life = Join-Path $Work 'bucket-lifecycle.json'
        Write-CgText $life '{"rule": [{"action": {"type": "Delete"}, "condition": {"age": 1}}]}'
        Assert-Ok (Invoke-Owner @('storage', 'buckets', 'update', "gs://$Bucket", "--lifecycle-file=$life") -Paid) 'bucket lifecycle'
        $made.sa = $true
        if (-not (Test-Ok @('iam', 'service-accounts', 'describe', $BuildSa, '--format=value(email)'))) {
            Assert-Ok (Invoke-Owner @('iam', 'service-accounts', 'create', 'cg-image-build',
                '--display-name=Community grader image build (temporary)') -Paid) 'build account create'
        }
        $bound = $false
        for ($i = 0; $i -lt 8 -and -not $bound; $i++) {  # a new account takes a moment to appear
            $r = Invoke-Owner @('storage', 'buckets', 'add-iam-policy-binding', "gs://$Bucket",
                "--member=serviceAccount:$BuildSa", '--role=roles/storage.objectViewer') -Paid
            $bound = $r.Code -eq 0
            if (-not $bound -and -not $script:CgDryRun) { Start-Sleep -Seconds 10 }
        }
        if (-not $bound) { Stop-CgFail 'the build account could not get read access to the bucket' }
        Write-CgPass 'private bucket, deleted after one day at the latest; the build account may only read it'

        Write-CgStep 'b upload the curator''s grader, images and competition data (about 23 GB)'
        Send-Stream 'stream-code' 'code.tar'
        Send-Stream 'stream-images' 'images.tar.gz'
        Send-Stream 'stream-data' 'data.tar'
        Write-CgPass

        Write-CgStep "b build VM $BuildName (paid: about EUR 0.32 an hour, deleted after 6 hours at the latest)"
        $entry = "$BuildName@$Zone@$(Format-CgUtc (Get-CgUtc))"
        Add-CgLedger $Ledger @{ event = 'start requested'; name = $BuildName; machine_type = 'e2-standard-8';
            provisioning_model = 'STANDARD'; euros_per_hour = $Rate; cap_seconds = 21600; purpose = 'community grader image build' }
        Add-CgLedger $Ledger @{ event = 'machine created'; name = $BuildName; zone = $Zone; entry = $entry;
            euros_per_hour = $Rate; note = 'written before the create call' }
        $buildCreated = Get-CgUtc
        $r = Invoke-Owner @('compute', 'instances', 'create', $BuildName, "--zone=$Zone",
            '--machine-type=e2-standard-8', '--image-family=ubuntu-2404-lts-amd64', '--image-project=ubuntu-os-cloud',
            '--boot-disk-size=60GB', '--boot-disk-type=pd-balanced', '--boot-disk-auto-delete',
            "--network=$BuildNet", "--subnet=$BuildSubnet", '--no-address',
            "--service-account=$BuildSa", '--scopes=https://www.googleapis.com/auth/devstorage.read_only',
            '--shielded-secure-boot', '--shielded-vtpm', '--shielded-integrity-monitoring',
            '--provisioning-model=STANDARD', '--max-run-duration=6h', '--instance-termination-action=DELETE',
            '--labels=purpose=community-regrade-build',
            "--metadata=block-project-ssh-keys=TRUE,enable-guest-attributes=TRUE,enable-oslogin=FALSE,cg-build-bucket=$Bucket",
            "--metadata-from-file=startup-script=$(Join-Path $PSScriptRoot 'build-image.sh')", '--format=json') -Paid
        if ($r.Code -ne 0) { Stop-CgFail "build VM create failed: $($r.Text)" }
        Write-CgPass 'the build runs at boot; progress follows'

        Write-CgStep 'b build progress (guest attributes cgbuild/)'
        if ($script:CgDryRun) {
            Write-Host '  (dry run) would poll guest attributes every 30 seconds until state done'
        } else {
            $state = ''
            $last = ''
            $until = (Get-CgUtc).AddMinutes(330)
            while ($state -notmatch '^(done|failed-)' -and (Get-CgUtc) -lt $until) {
                Start-Sleep -Seconds 30
                $ga = Invoke-Owner @('compute', 'instances', 'get-guest-attributes', $BuildName, "--zone=$Zone",
                    '--query-path=cgbuild/', '--format=json')
                if ($ga.Code -ne 0 -or $ga.Text -notmatch '\[') { continue }
                $rows = $ga.Text.Substring($ga.Text.IndexOf('[')) | ConvertFrom-Json
                $step = ''
                foreach ($row in @($rows)) {
                    if ($row.key -eq 'state' -and $row.value -match '^(done|failed-[a-z-]{1,20})$') { $state = $row.value }
                    if ($row.key -eq 'step' -and $row.value -match '^[a-z-]{1,20}$') { $step = $row.value }
                }
                if ($step -and $step -ne $last) { Write-Host ("  {0} step {1}" -f (Format-CgUtc (Get-CgUtc)), $step); $last = $step }
            }
            if ($state -ne 'done') { Stop-CgFail "the build did not finish (state '$state', last step '$last'); no image was made" }
            $status = ''
            for ($i = 0; $i -lt 40 -and $status -ne 'TERMINATED'; $i++) {
                Start-Sleep -Seconds 15
                $status = (Invoke-Owner @('compute', 'instances', 'describe', $BuildName, "--zone=$Zone", '--format=value(status)')).Text.Trim()
            }
            if ($status -ne 'TERMINATED') { Stop-CgFail "the build VM did not power off (status $status)" }
        }
        Write-CgPass 'checks and self-test passed; the build VM is off and has no SSH server'

        Write-CgStep "b image $ImageName (storage about EUR 0.05 per GB a month)"
        $r = Invoke-Owner @('compute', 'images', 'create', $ImageName, "--source-disk=$BuildName", "--source-disk-zone=$Zone",
            "--family=$Family", "--labels=purpose=community-regrade,code=$code12,index=$idx12", "--storage-location=$Region") -Paid
        if ($r.Code -ne 0) { Stop-CgFail "image create failed: $($r.Text)" }
        $size = ''
        if (-not $script:CgDryRun) {
            $size = (Invoke-Owner @('compute', 'images', 'describe', $ImageName, '--format=value(archiveSizeBytes,diskSizeGb)')).Text.Trim()
        }
        Add-CgLedger $Ledger @{ event = 'image created'; name = $ImageName; project = $Project; size = $size;
            euros_per_gb_month = 0.05; note = 'kept: the weekly batches boot from it' }
        $image = $ImageName
        Write-CgPass "$ImageName ($size)"
    }
    Copy-Item -LiteralPath (Join-Path $stageWin 'competition-index.json') -Destination (Join-Path $RecordDir 'competition-index.json') -Force

    # ------------------------------------------------------------------ c test batch (runner account)
    if ($SkipTest) {
        Write-Host '== c test batch skipped (-SkipTest)'
    } else {
        Write-CgStep 'c test batch: the curator''s own competition attempts, as the runner account'
        $valWin = Join-Path $Work 'validation'
        New-Item -ItemType Directory -Force -Path $valWin | Out-Null
        $r = Invoke-Wsl @('python3', '-I', '-B', "$script:repoWsl/cloudgrade.py", 'build-validation', '--queue', "$TestDir/queue.jsonl",
            '--index', "$recordWsl/competition-index.json", '--out', "$workWsl/validation", '--project', $Project,
            '--zone', $Zone, '--service-account', $ServiceAccount, '--record-dir', $RecordDir)
        if ($r.Code -ne 0) { Stop-CgFail "build-validation failed: $($r.Text)" }
        Write-Host "  $(($r.Text -split "`n")[-1])"
        $args2 = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', (Join-Path $PSScriptRoot 'run-batch.ps1'),
            '-Plan', (Join-Path $valWin 'plan.json'), '-EuroCap', '1.00', '-PollSeconds', '20')
        if ($script:CgDryRun) { $args2 += '-DryRun' }
        $old = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        try { & powershell.exe @args2 | Out-Host; $rb = $LASTEXITCODE } finally { $ErrorActionPreference = $old }
        if ($rb -ne 0) { Stop-CgFail "run-batch.ps1 failed (exit $rb)" }
        Write-CgPass 'test VM ran and was deleted'

        Write-CgStep 'd agreement and e isolation probe'
        if ($script:CgDryRun) {
            Write-Host '  (dry run) cloudgrade.py compare: no results in a dry run'
        } else {
            $old = $ErrorActionPreference
            $ErrorActionPreference = 'Continue'
            try {
                & wsl.exe -d $Distro -e python3 -I -B "$script:repoWsl/cloudgrade.py" compare --plan "$workWsl/validation/plan.json" `
                    --expected "$TestDir/recorded.jsonl" --also "$TestDir/results-final.jsonl" | Out-Host
                $code = $LASTEXITCODE
            } finally { $ErrorActionPreference = $old }
            if ($code -ne 0) { Stop-CgFail "the results were rejected or the probe failed (exit $code)" }
            Write-Host '  Google applied: no external address, no service account, 2-hour DELETE lifetime, Shielded VM (checked by run-batch.ps1 after the create)'
        }
        Write-CgPass
    }
} catch {
    Write-Host "FAIL: $($_.Exception.Message)" -ForegroundColor Red
    $failed = $true
} finally {
    # ------------------------------------------------------------------ f cleanup (always), then proof
    Write-Host '== f cleanup of every temporary resource (owner login)'
    try {
        if ($buildCreated) {
            $gone = Remove-CgVm $Project $Zone $BuildName -Owner
            $hours = ((Get-CgUtc) - $buildCreated).TotalHours
            Add-CgLedger $Ledger @{ event = 'machine gone'; name = $BuildName; zone = $Zone; hours = [math]::Round($hours, 4);
                euros = [math]::Round($hours * $Rate, 4); euros_per_hour = $Rate; gone = (Format-CgUtc (Get-CgUtc));
                closed_by = $(if ($gone) { 'deleted by first-run.ps1' } else { 'delete not proven; its 6-hour lifetime removes it' }) }
            $costs['b build VM'] = [math]::Round($hours * $Rate, 2)
        }
        if ($made.ContainsKey('router')) {
            [void](Invoke-Owner @('compute', 'routers', 'nats', 'delete', $Nat, "--router=$Router", "--region=$Region") -Paid)
            [void](Invoke-Owner @('compute', 'routers', 'delete', $Router, "--region=$Region") -Paid)
        }
        if ($made.ContainsKey('network')) {
            [void](Invoke-Owner @('compute', 'networks', 'subnets', 'delete', $BuildSubnet, "--region=$Region") -Paid)
            [void](Invoke-Owner @('compute', 'networks', 'delete', $BuildNet) -Paid)
        }
        if ($made.ContainsKey('addrquota')) {
            if (Set-CgAddressQuota '0') { Write-Host "  address quota in $Region back to 0" }
            else { Write-Host "  address quota in $Region NOT confirmed back at 0: lower it by hand" -ForegroundColor Red; $failed = $true }
        }
        if ($made.ContainsKey('bucket')) { [void](Invoke-Owner @('storage', 'rm', '--recursive', "gs://$Bucket") -Paid) }
        if ($made.ContainsKey('sa')) { [void](Invoke-Owner @('iam', 'service-accounts', 'delete', $BuildSa) -Paid) }
        Get-ChildItem -LiteralPath $Work -Recurse -File -Filter 'vm-*.cg-input-*.txt' -ErrorAction SilentlyContinue | Remove-Item -Force
        Get-ChildItem -LiteralPath $Work -File -Filter 'upload-*.cmd' -ErrorAction SilentlyContinue | Remove-Item -Force
        if (-not $script:CgDryRun -and (Test-Ok @('projects', 'describe', $Project, '--format=value(projectId)'))) {
            $left = @()
            if ($buildCreated -and (Test-Ok @('compute', 'instances', 'describe', $BuildName, "--zone=$Zone", '--format=value(name)'))) { $left += "VM $BuildName" }
            if (Test-Ok @('compute', 'routers', 'describe', $Router, "--region=$Region", '--format=value(name)')) { $left += "router $Router (with NAT)" }
            if (Test-Ok @('compute', 'networks', 'describe', $BuildNet, '--format=value(name)')) { $left += "network $BuildNet" }
            if ($made.ContainsKey('bucket') -and (Test-Ok @('storage', 'buckets', 'describe', "gs://$Bucket", '--format=value(name)'))) { $left += "bucket $Bucket" }
            if (Test-Ok @('iam', 'service-accounts', 'describe', $BuildSa, '--format=value(email)')) { $left += 'build account' }
            $script:CgImpersonate = $ServiceAccount
            $n = Invoke-CgReap $Project 0
            $script:CgImpersonate = $null
            if ($left.Count) {
                Write-Host "  NOT GONE: $($left -join ', '); delete them by hand (see docs/operations.md)" -ForegroundColor Red
                $failed = $true
            } else {
                Write-Host "  proven gone: build VM, NAT, router, build network, bucket and build account; grading VMs deleted now: $n"
            }
        }
        Write-Host '  kept: the image, the grading network, rules, DNS policy and runner account (all free but the image)'
    } catch {
        Write-Host "  cleanup problem: $($_.Exception.Message)" -ForegroundColor Red
        $failed = $true
    }
    # ------------------------------------------------------------------ g cost record
    try {
        Add-CgLedger $Ledger @{ event = 'first run finished'; result = $(if ($failed) { 'FAIL' } else { 'PASS' });
            step_euros = $costs; note = 'NAT and bucket cost a few cents; test batch VM costs are in the batch-firstrun ledger beside this folder' }
        Write-Host "== g cost record: $Ledger"
    } catch { Write-Host "  cost record problem: $($_.Exception.Message)" }
}
if ($failed) { exit 1 }
Write-Host 'PASS first run'
exit 0
