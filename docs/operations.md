# Daily operations

How the curator runs the community dataset day to day. Everything lives under
`A:\gemma-community-dataset\` on the NAS AI share.

## The daily flow

`python pipeline.py daily` runs ten steps in order. Each step is a command from
`collect.py`, `recognition.py`, `tools/regrade.py` or `cloudgrade.py`.

1. **discover**: Kaggle search for contribution datasets, plus `refs.txt`, minus `blocked.txt`.
2. **fetch**: download new or updated datasets into `inbox\`, within the size limits (see
   "Strangers' code" below). A refused download does not stop the run.
3. **ingest**: check and index the new downloads in `store\`. One bad bucket is refused on its
   own; the others go on.
4. **regrade-queue**: list the curator's own attempts the grader should check: a fixed sample
   (see below). Other contributors' attempts are never queued on this PC.
5. **regrade**: run the organiser's grader in WSL on that sample, 8 workers by default.
6. **regrade-import**: record the grades in the store, with a fixed reason text.
7. **grade-cloud**: grade other contributors' competition-task attempts on throwaway cloud VMs
   (see "Cloud grading" below). Off unless `cloud-grading.json` switches it on.
8. **report**: write one private report per contributor in `reports\`.
9. **recognition**: write cards in three styles (tiles, night, hero) and a badge per
   contributor, as SVG and PNG, in `recognition\<date>\`.
10. **export**: build the release folders in `release\<date>\`.

The first failing step stops the run. Later steps do not run. A rerun picks up where it
stopped: fetch skips unchanged datasets, ingest skips downloads it already indexed, the
grader skips attempts it already graded, and recognition and export skip when the store
has not changed. Recognition and export build in a `.partial` folder first and only rename
it into place when it is complete.

## Card pictures

The recognition step draws the PNG copies of cards and badges with resvg. resvg has no script
engine, so a hostile name has nothing to run. Chrome never draws the curator's copies. Without
resvg or the Manrope font file, the step stops with the reason and writes no PNG.

- **Program.** resvg 0.50.0 for Windows x86_64, from the official release (published
  11 November 2026):
  `https://github.com/linebender/resvg/releases/download/v0.50.0/resvg-win-x86_64.zip`.
  SHA-256 of the zip: `e4817e40ac63d3eb5c9e5762526cf6cc91f0cc108de38cd09dd60be765184efd`. It
  matched the digest GitHub publishes for that asset (checked 3 December 2026). SHA-256 of the
  unpacked `resvg.exe`: `905cbc0b9af8a0275e832c5b7608d05f75b69abc176b232975552004d8c48a1f`.
- **Where.** `C:\Users\jason\.local\resvg\0.50.0\resvg.exe`, outside AppData and not on PATH.
  `GEMMA_RESVG` names another copy; `recognition.py --resvg PATH` does the same for one run.
- **Fonts.** `manrope.ttf` from `C:\Users\jason\CodingProjects\Visual Future\website\public\fonts`
  (`GEMMA_FONTS` names another folder). resvg loads the .ttf, .otf and .ttc files in that folder
  and no system fonts, so a Latin card looks the same on every machine. Text with letters
  Manrope lacks (Chinese, Japanese) also gets the system fonts, since resvg would draw boxes.
  resvg ignores tabular figures, so small numbers use Manrope's normal digits.
- **Nothing else loads.** Before resvg sees a card, `cards.safe_svg` removes images, scripts,
  external links, `@import` and on-event attributes. resvg reads the result from stdin, with an
  empty resources folder and an environment without tokens.
- **Update.** Download the new Windows asset only, compare its SHA-256 with the digest on the
  release, unpack it into `C:\Users\jason\.local\resvg\<version>\`, change `RESVG_VERSION` in
  `cards.py`, then draw the sample cards with both versions and compare them.
- **Elsewhere.** A contributor's preview card (`pack.py build`) uses resvg when it is installed
  or on PATH, else the locked-down Chrome. The forum picture `docs/cards/post-collage.png` is an
  HTML page with made-up examples, so it stays on the locked-down Chrome.

## Discovery and private datasets

The Kaggle CLI (2.2.4) cannot list private datasets shared with you. It lists public
search results, your own datasets and one user's public datasets. Private contributions
therefore need their refs in `refs.txt`, one per line, as `owner/slug` or the dataset URL.
Contributors post their links in the forum thread; copy them into that file.

The Kaggle software library underneath does define a "shared with me" list. The CLI never
uses it, and nobody has checked that Kaggle answers it. `--shared-discovery` tries it. Test
it once by hand before relying on it.

## The curator's own contribution

The curator's runs (owner `jasonkrijgsman`) were graded by the official grader when they ran,
and they hold over a hundred thousand attempts. Regrading all of them would take the grader
for days. So `regrade-queue` sends only a sample of 300 of them, plus 300 reference fixes of
the curator's public tasks, as a check that the regrade agrees with the recorded grades. The
sample is the 300 attempt keys with the lowest SHA-256, so every daily run picks the same
ones. The other attempts keep their recorded grade (`resolved`); `export` uses it as
`resolved_final` when no regrade exists. The queue step skips them without reading their files.

Change it per run with `collect.py regrade-queue --curator-sample N` (or `--curator` for
another owner). A larger N grades more; earlier grades stay.

## What runs by itself

The daily task runs `tools\daily-collect.ps1`. It decrypts the Kaggle token for that run
only and starts the pipeline. Register it once in your own PowerShell:

```powershell
cd C:\Users\jason\CodingProjects\gemma-community-dataset
.\tools\daily-collect.ps1 -Register      # daily at 04:30
.\tools\daily-collect.ps1 -Unregister    # remove it
```

The grader needs the NAS share inside WSL. The task mounts it with `--mount-wsl` when it is
missing. By hand: `wsl -d Ubuntu-24.04 -u root -e mount -t drvfs A: /mnt/a`.

## What needs the curator

- **Approvals.** `python collect.py approve-public OWNER` (run from the NAS folder) checks
  the contributor's public bucket and adds their Kaggle username and its checksum to
  `approvals/approvals.json`. `python deliver.py approvals --yes` then versions the public
  dataset `jasonkrijgsman/gemma4-agent-community-approvals`, which `pack.py publish` reads.
  The first run creates it as a public dataset. `--revoke` removes an approval; publish the
  list again afterwards.
- **Collisions.** When two owners hold the same attempt, settle it with
  `collect.py resolve-collision`.
- **The Hugging Face token.** Log in once with `hf auth login`. Nothing is created
  without it.
- **Outward steps.** `deliver.py` does each one separately. Without `--yes` it only shows
  what it would do.
  - `python deliver.py hf-release --hf-user NAME`: the public release, cards and badges.
  - `python deliver.py kaggle-private`: a new version of your private Kaggle dataset.
  - `python deliver.py packs`: one private Kaggle dataset per contributor.
  - `python deliver.py announce`: a draft forum update. It is never posted for you.
- **Sharing clicks.** Kaggle has no share command. `packs` writes
  `deliver\SHARING-CHECKLIST.md`: open each link, choose Settings, then Sharing, and add the
  named user as a viewer.
- **Forum posts.** Post the announce draft yourself.

## Where the logs are

- `logs\daily-<time>.log`: every command and its output.
- `logs\daily-<time>.json`: the summary, with the status of each step.
- `logs\last-verdict.txt`: one line, PASS or FAIL with the failing step.
- `logs\task-verdict.txt`: one line from the scheduled task.

The token never appears in a log. The pipeline removes it from every line.

Logs, summaries and verdicts never quote contributed text: no usernames, dataset slugs,
folder or file names, or test output. A contribution shows as a short hash with a fixed reason
code, such as `refused: dataset 8c5de22f9c: dataset-too-large`. AI agents read these logs, so
text a stranger chose must not reach them. To find the dataset behind a hash:

- `python cloudgrade.py tag OWNER/SLUG` prints the hash of a known dataset.
- `inbox\refused.jsonl` lists refused downloads with their dataset and full reason.
- `store\ingest-rejections.jsonl` lists refused buckets with their folder and reason.

## Rerun one step

Each step is a plain command. Run it from the NAS folder:

```powershell
cd A:\gemma-community-dataset
python C:\Users\jason\CodingProjects\gemma-community-dataset\collect.py report --out reports
```

`python pipeline.py daily --dry-run` lists every step's command. A full rerun is also
safe: it skips what is already done.

## A contributor's upload contains a secret

1. Do not run any `deliver.py` step until it is gone.
2. Delete the local copies: the folder in `inbox\`, its `.fetched.json` stamp, and any
   `release\` and `deliver\` folder made since it arrived.
3. Run `python collect.py ingest` again so the store forgets it.
4. Tell the contributor in the forum thread, without repeating the secret. Ask them to
   revoke the key and to delete the dataset on Kaggle (old versions stay downloadable).
5. Never republish anything that held it. Wait for their new upload.

## Strangers' code: what protects the machine

**What runs.** Regrading applies a patch and runs the task's tests with the organiser's
grader. Since 3 December 2026 regrading on Kernreactor runs only the curator's own attempts.
Other contributors' attempts are graded on throwaway cloud VMs ("Cloud grading" below), with
the same container settings plus gVisor. What still reaches Kernreactor from strangers is their
archives: fetch downloads and unpacks them, and nothing in them is run.

**What protects the machine.** `tools/regrade.py` gives every grading container these
settings and checks them with `docker inspect` before the container starts:

- A fresh container from the organiser's image, removed afterwards. Files are copied in.
  No host folder, volume, device or Docker socket is mounted. Any other container option
  is refused.
- No network.
- 4 GB memory, 2 CPUs, at most 1024 processes, 8192 open files, files up to 1 GB each, no
  core dumps.
- Every Linux capability dropped, and no-new-privileges. Root inside the container cannot
  change file owners, make devices, mount, or gain rights through setuid programs. The
  26-attempt check of 3 December 2026 gave the same grades with no capability given back.
- A container whose own files pass 10 GB is stopped (`--max-container-disk-gb`). Docker
  Desktop ignores per-container disk quotas, and its disk lives on C:.
- Tests stop after 300 seconds, a grading worker after 30 minutes.

When a setting cannot be applied or checked, the attempt is not graded: `resolved: null`
with a note that starts "not graded: container hardening".

`collect.py fetch` refuses a dataset that Kaggle lists above 20 GB, and stops a download
that passes 20 GB. It refuses an archive that unpacks to more than 40 GB in total, packs
more than 100 times (for archives above 100 MB), holds more than 500,000 files, or writes
outside its folder. It keeps 60 GB free on the target drive. A refused dataset keeps its
previous copy. The reason is in the run summary (`refused_downloads` in
`logs\daily-<time>.json`) and on the verdict line. `--allow-large OWNER/SLUG` (on `fetch`
or `pipeline.py daily`) lifts the size cap for one dataset.

A canary task tried to break out on 3 December 2026. It started 1,020 of 3,000 processes,
had no network, saw no `/mnt/c` and no Docker socket, had its 2 GB file stopped at 1 GB and
its many files stopped at the disk cap. Writes outside `/workspace` stayed inside the
container and were gone afterwards.

**What remains.** On Kernreactor every container shares the WSL 2 kernel with the other work
on this machine. A kernel bug that lets code leave a container would reach that virtual
machine, and through it the Windows drives WSL mounts (`/mnt/c`, `/mnt/s`). That is why only
the curator's own attempts are graded here. A container can still use its 2 CPUs and 4 GB for
300 seconds, and can write a few GB past the disk cap before the watch stops it. For datasets
from `refs.txt` Kaggle gives no size up front, so fetch learns it only while downloading.

**A contribution looks malicious** (a "not graded: container hardening" note, a zip bomb,
tests that probe the network or the host):

1. Stop the work. `Disable-ScheduledTask "Gemma community dataset daily"`. In WSL, stop a
   running grader with `pkill -f tools/regrade.py`, then
   `docker rm -f $(docker ps -aq --filter label=community-regrade.owner)`.
2. Add the owner's Kaggle username to `blocked.txt` in the root folder (one username or
   `OWNER/SLUG` per line). discover and fetch skip it from then on.
3. Remove the inbox copy: its folder in `inbox\` and its `.fetched.json` stamp. Without
   the patch files, regrade-queue records its attempts as not resolved and queues nothing.
4. Tell the contributor in the forum thread what was found, in plain words.
5. Never regrade it again, also not a new version: leave it in `blocked.txt`. Then
   `Enable-ScheduledTask "Gemma community dataset daily"`.

## Cloud grading

**What it is.** Other contributors' attempts on competition tasks are graded on throwaway
virtual machines (VMs) in a separate Google Cloud project, `gemma-community-grader`. Each VM
grades one contributor and is deleted afterwards. There is no network path between this PC and
a VM. In this version only competition tasks are graded in the cloud. Contributors' own tasks
need their snapshots, which a later version will bring; those attempts stay ungraded until then.

**Set up once.**

1. Jason approves the project, then runs `tools\vm\create-project.ps1` in his own PowerShell.
   It prints every step and asks for `yes`. It makes the project, a network with no way out,
   a DNS server that answers nothing, a EUR 20 monthly budget with alerts, low quotas (no GPUs,
   24 CPUs, no external addresses) and a narrow service account.
2. Then `tools\vm\first-run.ps1` builds the grading image in the same project, grades the
   curator's own 6 competition attempts on one VM as a test, proves that VM is cut off, deletes
   every VM and temporary resource, and writes a cost record. Its header lists the cost of each
   step (under EUR 3 for the run, plus the image at about EUR 1 to 2 a month).
   - The build runs under the owner login, during this script only. The runner service account
     gets no rights on anything the build uses.
   - The build uses a separate temporary network with Cloud NAT, so the build VM reaches the
     package servers without an external address. The grading network never changes.
   - No SSH is used. The curator's grader, grading images and competition data (about 23 GB)
     stream from WSL into a temporary private bucket. The build VM reads them with a read-only
     token of a temporary build account and builds at boot (`tools\vm\build-image.sh`). It
     reports each step in guest attributes, removes its SSH server and powers off.
   - Afterwards the script deletes the build VM, NAT, router, build network, bucket and build
     account, and checks that each one is gone. If one is not, it says which; delete it in the
     console.
   - Cloud NAT needs one NAT address. If the address quota of 0 refuses it, the script stops
     before the upload. Raise `IN_USE_ADDRESSES` in europe-west4 to 1, run the script again, and
     lower it back to 0 afterwards. Grading VMs never get an address either way.
3. To switch the batch on, put `cloud-grading.json` in the root folder with
   `{"enabled": true}`. Every other setting has a default (`DEFAULTS` in `cloudgrade.py`).
   Without the file, or with `"enabled": false`, nothing runs.

**How a batch works.**

1. The `grade-cloud` step does something only when at least 5 contributors wait, or 7 days
   have passed since the last batch.
2. At home each waiting patch is read and screened. A patch that adds an exit hook, test-runner
   internals, a JUnit file, `sys.argv`, `sys.modules`, `ctypes` or a similar trick is not sent.
   It is recorded as not graded, with the reason "screened". An empty patch counts as not
   resolved. A task the image cannot grade counts as not graded.
3. The rest goes into one input per VM: task numbers and patch texts only. No usernames and no
   attempt keys reach the VM.
4. `tools\vm\run-batch.ps1` creates each VM with its input in the instance metadata. The VM has
   no external address, no service account, no SSH server and no working DNS. Its network
   refuses all traffic in both directions. Google deletes it after 2 hours in any case.
5. The VM grades at boot with the organiser's grader under gVisor. It writes one verdict and
   one reason letter per patch into its guest attributes, and the same lines to its serial port.
6. Home reads those through the Google Cloud API, checks them and deletes the VM. A result with
   an unknown key, an unknown reason, a different number of patches or a failed isolation check
   is thrown away whole. Its patches wait for the next batch.
7. Valid grades go into the store with `regrade_kind` set to `cloud-unverified-screened`. Such
   a fix counts as fixed, but never as a rare or hardest fix until the curator has read the
   patch. `python cloudgrade.py claims --root ROOT` lists those fixes;
   `python cloudgrade.py confirm-fix --root ROOT KEY` records the check.

**What it costs.**

- One VM costs about EUR 0.32 an hour, billed per second. A contributor with 40 patches gets
  32 minutes of planned time, at most EUR 0.17. The VM is deleted as soon as its results
  arrive, so the bill is usually lower. Expect roughly EUR 6 per 100 contributing teams.
- The image costs about EUR 0.05 per GB a month: EUR 1 to 2 a month.
- Each run has a cap, EUR 15 by default (`euro_cap_per_run`). The step plans each VM's time
  ahead and adds VMs only while the plan stays under the cap; the rest wait for the next batch.
  The batch script refuses a plan above the cap, and deletes each VM at its planned time at
  the latest. If this PC dies during a batch, Google's 2-hour limit is the worst case: about
  EUR 0.65 per VM that had started.
- Cost records: `C:\Users\jason\.gemma-gce\community-regrade\`, with `budget.json` and one
  ledger per batch.

**How to stop it.**

1. Set `"enabled": false` in `cloud-grading.json`, or delete the file.
2. Delete any grading VM that still runs:
   `powershell -File tools\vm\reap.ps1 -MaxAgeMinutes 0`.
3. To stop the image storage cost too, delete the image:
   `gcloud compute images delete community-grader-DATE --project=gemma-community-grader`.

**A batch looks wrong.**

1. Read `ROOT\state\cloud\BATCH\summary.json` and the `vm-NN.outcome.json` files. They hold
   counts and fixed reason codes only.
2. A rejected VM leaves its patches waiting. After 2 failed batches a contributor is held:
   their hash is listed under `failures` in `ROOT\state\cloud-grading.json`. Delete that entry
   to try again.
3. A contributor whose batches keep failing, or whose screened patches look like attacks: add
   the owner to `blocked.txt` and tell them in the forum thread.
4. Grades that look too good: run `cloudgrade.py claims` and read those patches before any card
   or report shows them as rare or hardest.
5. To import saved results again: `python cloudgrade.py import --root ROOT --batch-dir DIR`.
6. Run the reaper, and check the console for VMs labelled `purpose=community-regrade`.

**Credentials.** The batch acts as the service account `community-grader-runner`, through
impersonation from the owner login. Each token lasts one hour, and no key file exists. The owner
login's own refresh token on this PC remains the weak point. The header of
`tools\vm\create-project.ps1` explains the trade-off.
