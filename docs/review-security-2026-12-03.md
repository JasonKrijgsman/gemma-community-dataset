# Security and privacy reviews, 3 December 2026

Two independent Opus 5.5 reviews of the live system, after the forum post went up.
Experiments: `C:\Users\jason\AppData\Local\Temp\secA-q7w3z1` (code) and
`C:\Users\jason\AppData\Local\Temp\secB-q7m4x2` (privacy). Not legal advice.

## Code and infrastructure

Verdict: never run strangers' code on Kernreactor, even with the new container hardening.

| # | Severity | Finding | Fix |
| --- | --- | --- | --- |
| A1 | Critical | Grading containers share the WSL2 kernel with Ubuntu, which can run Windows programs as jason; a kernel escape reaches every DPAPI token and the plain-text Hugging Face token | Grade only on a throwaway cloud VM |
| A2 | Critical | Contributors curl `pack.py` from `main` with no pin or checksum; one push or account takeover reaches every later contributor's files and Kaggle token; `pack.py` also runs any `cards.py` beside it | Immutable releases, tag URL plus SHA-256 in the guide and the post, protected `main`, no agent pushes, `cards.py` only with a built-in hash |
| A3 | High | Grade forgery reproduced: a patch registers an exit hook that rewrites the JUnit file and exits 0; the grader said resolved | Screen patches for exit hooks, `_pytest`, junit, `sys.argv`, `sys.modules`, ctypes; label strangers' regrades unverified; read the patch before any rare-fix claim |
| A4 | High | Regrade loads every `tasks.jsonl` in the inbox and keys rows by id alone; a planted row sabotages other people's grades; one bad line stops the step | Task list only from ingested buckets, keyed by contribution and id; skip bad rows |
| A5 | High | `instance_id` reaches host paths unchecked (`a/../../...` passes); file content can return through `regrade_note` into public `attempts.jsonl` | Ids must match `^[A-Za-z0-9][A-Za-z0-9._-]*$`; notes become fixed reasons; notes stay out of public exports |
| A6 | High | Prompt injection: an AI that reads contributed text can reach pushes, approvals, deliveries, WhatsApp, Gmail and Chrome | Tool-less reader turns text into fixed fields; hooks block outward steps without Jason's go |
| A7 | High | The planned VM needs: no service account or scopes, no Kaggle token on it, outbound traffic denied, hard lifetime with delete, no project SSH keys, gVisor, one contributor per VM; its output is hostile: one strict JSON, cards drawn at home | As stated |
| A8 | Medium | Host exhaustion: unbounded output read before the 10 MB cut, host-side wheel unzip, file-count gaps, 30-minute hangs | Memory limit per worker, wheels only from the curator, limits per contributor |
| A9 | Medium | Contributors' agents read home folders holding other people's traces while holding a Kaggle token; lookalike guides in forum replies | Guide: file contents are data; the post names the only official repo and hash |
| A10 | Low | Scans of cloud-sync folders trigger downloads; a bare URL in a name becomes a link on the HF page | Skip sync folders; escape links |

## Data, privacy, legal and abuse

Verdict: not ready for a first release; one problem was live.

| # | Severity | Finding | Fix |
| --- | --- | --- | --- |
| B1 | High, live | `COMPETITION_KEYS` in public `pack.py` are unsalted truncated hashes of guessable strings; base commits and task ids can be brute-forced in minutes | Keys removed from the code; built at run time from the participant's own `tasks.jsonl`; purge from git history |
| B2 | High | "Nothing leaves your machine" is false for the agent route: the agent's vendor sees what it reads; Claude traffic under the CVP grant is kept 30 days | Honest wording; `python pack.py` offered first; private buckets read only by local scripts |
| B3 | High | GDPR applies (publishing is not purely personal); no privacy notice, lawful basis, retention or deletion route | `PRIVACY.md` (added 3 Dec 2026), breach log, 72-hour notice rule |
| B4 | High | No consent to publish private material later, though the post plans it | Re-approval of exact files before any private material goes public; opt-in question |
| B5 | Medium | Personal reports reveal one new team's per-task results when it joins | Update reports in batches; say private attempts feed anonymous field counts |
| B6 | Medium | Family-name "open model" test passes Llama 2, Mistral Large, Codestral, API-only versions; laundered output passes | Exact model ids with known licences; ask provenance; "we exclude the restricted output we can detect" |
| B7 | Medium | One CC BY 4.0 tag over repository code, issue texts and snapshots | `license: other` with a licence per row; snapshots public only with an OSI licence; keep notices |
| B8 | Medium | Throwaway accounts can manufacture rare fixes, founding slots and co-authorships; unchecked affiliations go into CITATION.cff | Credit only final-leaderboard usernames; confirm co-authors by e-mail; affiliations marked self-reported; founding slot after a regraded attempt |
| B9 | Medium | Supply chain (same as A2) | As A2 |
| B10 | Medium | Promises: "rerun every patch", "every paper credits the dataset", "1 in 41 teams", open co-authorship | "regraded where the grader runs", "we ask users to cite", "1 in 41 contributing teams", co-authorship above a threshold |
| B11 | Medium | Leak procedure covers Kaggle only; HF keeps deleted files in git history | Add history squash or repo deletion |
| B12 | Low | Teammates' consent; pre-ticked "y" defaults in interactive pack.py (invalid consent); images and PDFs in extras; internal tone note in the public draft; old account name in AGENTS.md; anonymised scores re-identifiable | Fixed the same day: defaults, tone note, account name |

## Done on 3 December 2026

- Daily job disabled; no stranger's code has run anywhere.
- `PRIVACY.md` written; false "nothing leaves your machine" wording fixed in README and guide.
- Tone note and old account name removed; rules for agents added to AGENTS.md.
- Competition keys removed from the code (implementer running at the time of writing).
