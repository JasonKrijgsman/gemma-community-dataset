# Daily operations

How the curator runs the community dataset day to day. Everything lives under
`A:\gemma-community-dataset\` on the NAS AI share.

## The daily flow

`python pipeline.py daily` runs nine steps in order. Each step is a command from
`collect.py`, `recognition.py` or `tools/regrade.py`.

1. **discover**: Kaggle search for contribution datasets, plus `refs.txt`, minus `blocked.txt`.
2. **fetch**: download new or updated datasets into `inbox\`, within the size limits (see
   "Strangers' code" below). A refused download does not stop the run.
3. **ingest**: check and index the new downloads in `store\`.
4. **regrade-queue**: list the attempts the official grader has not graded yet. For the
   curator's own contribution it lists only a fixed sample (see below).
5. **regrade**: run the organiser's grader in WSL, 8 workers by default.
6. **regrade-import**: record the grades in the store.
7. **report**: write one private report per contributor in `reports\`.
8. **recognition**: write cards in three styles (tiles, night, hero) and a badge per
   contributor, as SVG and PNG, in `recognition\<date>\`.
9. **export**: build the release folders in `release\<date>\`.

The first failing step stops the run. Later steps do not run. A rerun picks up where it
stopped: fetch skips unchanged datasets, ingest skips downloads it already indexed, the
grader skips attempts it already graded, and recognition and export skip when the store
has not changed. Recognition and export build in a `.partial` folder first and only rename
it into place when it is complete.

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

**What runs.** Regrading applies each contributor's patch and runs the task's tests with the
organiser's grader. For a contributor's own tasks, the tests and the repository snapshot are
theirs too. So code from strangers runs on Kernreactor, in WSL `Ubuntu-24.04` with Docker
Desktop. Downloads are strangers' archives, unpacked on the target drive.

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

**What remains.** Every container shares the WSL 2 kernel with the other work on this
machine. A kernel bug that lets code leave a container would reach that virtual machine,
and through it the Windows drives WSL mounts (`/mnt/c`, `/mnt/s`). The settings make that
much harder, not impossible. A container can still use its 2 CPUs and 4 GB for 300 seconds,
and can write a few GB past the disk cap before the watch stops it. For datasets from
`refs.txt` Kaggle gives no size up front, so fetch learns it only while downloading.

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
