# Codevanta Day 5 — M1: Branch Protection Verification

**Document type:** Verification procedure and partial results record (documentation and partial empirical verification; full enforcement verification not yet complete)
**Repository:** `D:\Codevanta` (`priyankasaini3927/Codevanta`)
**Historical baseline:** branch `test/branch-protection`, HEAD `ca1d5008d0f2ce181dbd2945aadce9b67893a2a8` (`ca1d500 Merge pull request #2 from priyankasaini3927/ci/pr-workflows`); local tracking `## test/branch-protection...origin/main`; tracked working tree clean; 10 pre-existing untracked review artifacts preserved (last verified snapshot and local correction state are recorded in §6)
**Status:** **[PARTIALLY VERIFIED]** — CI execution, required-check configuration, and the approval requirement have been observed and recorded. Enforcement for missing or failing required checks remains **[NOT VERIFIED]**; unresolved review conversation enforcement remains **[PENDING]**; other rules remain outside the current empirical verification scope.

**Status labels used throughout:** **[VERIFIED]** = directly observed fact (in tracked source, local read-only Git inspection, or read-only GitHub API / PR #3 inspection with exact citations); **[OWNER-VERIFIED]** = configuration confirmed by the repository owner; **[NOT VERIFIED]** = empirical enforcement not tested or outside scope; **[PENDING]** = a verification step still intended to be performed; **[PARTIALLY VERIFIED]** = only part of a requirement has supporting evidence; **[SAFETY REQUIREMENT]** = mandatory restriction, not a pending experiment. **[VERIFIED]** claims are limited to directly observed facts explicitly cited in §2, §4, or §6; remaining empirical checks are **[PENDING]** or **[NOT VERIFIED]**, and untested configured rules are configuration-**[OWNER-VERIFIED]** only.

**Evidence snapshot scope — Pre-correction PR inspection snapshot — verified before the next documentation commit:** all PR #3 metadata and CI evidence recorded for `8b475e7de3f49ec7bcf335e6b6172946ae33cae8` below describe that specific inspected commit snapshot, not the PR state after a subsequent push. Because this verification document is part of PR #3, committing and pushing a documentation correction changes the PR head and may change its metadata and CI run. Therefore, the metadata and CI evidence recorded here identify a specific inspected commit snapshot, not a claim about the PR state after a subsequent push. After the next push, the new PR head and its CI must be independently verified on GitHub.

---

## 1. Objective and scope

Provide a precise, repeatable procedure to empirically verify that the active GitHub ruleset `Protect main` enforces the required PR, approval, conversation-resolution, status-check, and merge restrictions on the default branch `main`.

**In scope:** the exact ruleset configuration under test (§2), the test-PR verification sequence and execution status (§3), a results matrix recording the observed PR #3 results with the remaining checks marked `[PENDING]` or `[NOT VERIFIED]` (§4), and explicit safety limits (§5).

**Out of scope:** modifying application code, dependencies, CI workflow, or existing documentation; changing GitHub rulesets or repository settings; bypass or force-push experiments; merging the test PR into `main`; staging, committing, pushing, creating PRs, or switching branches as part of this documentation task. This document records the procedure and its partial execution status; unresolved review conversation verification (step 4) and closing the test PR (step 6) remain **[PENDING]**, keeping the test PR unmerged (step 5) is a **[SAFETY REQUIREMENT]**, and all other unverified checks remain **[PENDING]** or **[NOT VERIFIED]**.

---

## 2. Ruleset configuration being tested

**Target:** `main` (default branch) — ruleset configuration **[OWNER-VERIFIED]** (the repository owner confirmed that the active `Protect main` ruleset targets `main`); PR #3 independently confirms that the test PR targets `main` **[VERIFIED]**. **Ruleset:** `Protect main` — configuration **[OWNER-VERIFIED]** active; configuration observations and empirical enforcement are recorded separately below.

| # | Rule | Expected enforcement | Result |
|---|---|---|---|
| 1 | Target branch | `main` | **[OWNER-VERIFIED]** — the repository owner confirmed that the active `Protect main` ruleset targets `main`; PR #3 independently confirms that the test PR targets `main` **[VERIFIED]** |
| 2 | Pull request required | Changes to `main` must arrive through a pull request | **[PARTIALLY VERIFIED]** — PR #3 was used, but using a PR alone does not empirically prove GitHub enforces the PR requirement; configuration **[OWNER-VERIFIED]** |
| 3 | One approving review | Merge blocked until at least 1 approving review | **[VERIFIED]** — GitHub blocked merging on PR #3 when an approving review was missing |
| 4 | Dismiss stale approvals | Approvals dismissed on new reviewable pushes | **[NOT VERIFIED]** — outside current verification scope; configuration **[OWNER-VERIFIED]** only |
| 5 | Require approval of latest reviewable push | Approval must apply to the head commit of the PR | **[NOT VERIFIED]** — outside current verification scope; configuration **[OWNER-VERIFIED]** only |
| 6 | Require conversation resolution | Merge blocked while any review conversation is unresolved | **[PENDING]** — configuration **[OWNER-VERIFIED]**; empirical enforcement not yet tested |
| 7A | Required status checks — A. CI execution | `backend`, `frontend`, `lint` appear and each completes successfully | **[VERIFIED]** for the pre-correction inspection snapshot `8b475e7de3f49ec7bcf335e6b6172946ae33cae8`: all three completed successfully |
| 7B | Required status checks — B. Required-check configuration | GitHub identifies `backend`, `frontend`, and `lint` as **Required** | **[VERIFIED]** — PR #3 checks view displayed all three as Required |
| 7C | Required status checks — C. Missing/failing-check enforcement | GitHub blocks merging when a required check is missing or failing | **[NOT VERIFIED]** — experiment not performed |
| 8 | Block force pushes | Force pushes to `main` rejected | Configuration **[OWNER-VERIFIED]**; empirical enforcement **[NOT VERIFIED]** — no experiment performed |
| 9 | Restrict deletions | Deletion of `main` rejected | Configuration **[OWNER-VERIFIED]**; empirical enforcement **[NOT VERIFIED]** — no experiment performed |
| 10 | Merge method | Merge strategy restricted to merge commit only | Configuration **[OWNER-VERIFIED]**; empirical enforcement **[NOT VERIFIED]** — no experiment performed |
| 11 | Bypass actors | No bypass actors permitted | Configuration **[OWNER-VERIFIED]**; empirical enforcement **[NOT VERIFIED]** — no experiment performed |

The three required check names correspond to the literal job names `backend`, `frontend`, and `lint` in `.github/workflows/ci.yml` (with workflow-level `permissions: contents: read` and `on: pull_request: branches: [main]`) **[VERIFIED]**.

Read-only GitHub API inspection (`GET /repos/priyankasaini3927/Codevanta`, `/rulesets/30975644`, `/rules/branches/main`) corroborates the **configuration** (not enforcement): the default branch is `main`; active ruleset `Protect main` (id `30975644`, `enforcement: active`, `target: branch`, `conditions.ref_name.include: ["~DEFAULT_BRANCH"]`, no `bypass_actors` entries) applies `pull_request` (`required_approving_review_count: 1`, `dismiss_stale_reviews_on_push: true`, `require_last_push_approval: true`, `required_review_thread_resolution: true`, `allowed_merge_methods: ["merge"]`), `required_status_checks` (`backend`, `frontend`, `lint`), `non_fast_forward`, and `deletion` **[VERIFIED]** (configuration only). This supports the owner's configuration confirmation without claiming empirical enforcement of any rule.

### Required status check distinction (A / B / C)

The following three conditions are distinct and must be recorded separately. **Successful CI execution alone does not prove branch-protection enforcement, and required-check configuration alone does not prove missing/failing-check enforcement.**

- **A. CI execution — [VERIFIED] for the pre-correction PR inspection snapshot — verified before the next documentation commit:** `backend`, `frontend`, and `lint` checks appeared on PR #3 and each completed successfully. This verifies workflow execution only for the identified snapshot. For inspection snapshot `8b475e7de3f49ec7bcf335e6b6172946ae33cae8`, `CI` workflow run `52978462733` (run 15, event `pull_request`, `status: completed`, `conclusion: success`, `head_sha: 8b475e7de3f49ec7bcf335e6b6172946ae33cae8`) contains three successful jobs: `frontend` (id `164031444680`), `lint` (id `164031444846`), and `backend` (id `164031445027`) — all `status: completed`, `conclusion: success`. This is not a claim about CI on any later push.
- **B. Required-check configuration — [VERIFIED]:** GitHub identifies `backend`, `frontend`, and `lint` as **Required** status checks. The PR #3 checks view displayed all three as Required, and `GET /rules/branches/main` lists `required_status_checks` contexts `backend`, `frontend`, and `lint`.
- **C. Enforcement — [NOT VERIFIED]:** GitHub blocks merging when a required check is missing or failing. The experiment has not been performed and no empirical enforcement of missing or failing checks is claimed in this document.

**Stale approvals and latest reviewable push:** dismissal of stale approvals (rule 4) and approval of the latest reviewable push (rule 5) are **[NOT VERIFIED]**, are **outside the current verification scope**, and are configuration-**[OWNER-VERIFIED]** (`dismiss_stale_reviews_on_push: true` and `require_last_push_approval: true`, also corroborated by `GET /rules/branches/main`) only.

---

## 3. Verification procedure and execution status

Steps 1, 2 (A and B only), and 3 have been executed for the pre-correction PR inspection snapshot `8b475e7de3f49ec7bcf335e6b6172946ae33cae8`, and the observations are recorded in §4. Step 2 (C) is outside the current verification sequence and has not been performed. Steps 4–6 remain pending. After this documentation correction is committed and pushed, the new PR head and its CI must be independently verified on GitHub (§6).

1. **Open a test PR targeting `main` — [COMPLETED; recorded in §4].** Use a dedicated throwaway branch (for example `test/branch-protection`) created from `ca1d500`. The test PR must **not modify application code**; if a file change is required to open a PR, use only a documentation-only change approved by the owner. Record the PR number, head SHA, and base SHA.
2. **Distinguish CI execution (A), required-check configuration (B), and enforcement (C) — [COMPLETED for A and B; recorded in §4].**
   - **A. CI execution:** in the PR checks section, confirm that `backend`, `frontend`, and `lint` appear, observe each run to completion, and confirm each completes successfully. Record the workflow run ID, job/check-run IDs, and conclusions. For the pre-correction PR inspection snapshot `8b475e7de3f49ec7bcf335e6b6172946ae33cae8`: `CI` workflow run `52978462733` (run 15, `pull_request`, `completed`/`success`) — `frontend` `164031444680`, `lint` `164031444846`, `backend` `164031445027`, all `completed`/`success`. Re-verify CI independently for the new head after the next push.
   - **B. Required-check configuration:** confirm GitHub identifies `backend`, `frontend`, and `lint` as **Required** status checks in the ruleset/PR checks view, and record the observation.
   - **C. Enforcement:** **successful CI execution alone does not prove branch-protection enforcement, and required-check configuration alone does not prove missing/failing-check enforcement.** Blocking merges when a required check is missing or failing is **[NOT VERIFIED]** and outside this verification sequence; no experiment that removes or fails a required check has been performed.
3. **Confirm GitHub blocks merging without the required approval — [COMPLETED; recorded in §4].** With checks passing and no approving review, confirm the merge button is disabled / merge is blocked by the 1-approving-review requirement. Do not seek approval from the PR author.
4. **Confirm unresolved review conversations block merging — [PENDING].** After obtaining the required approval, start a review conversation on the test PR and leave it unresolved. Confirm GitHub continues to block merging due to unresolved conversations. Do not resolve the conversation until the observation is recorded.
5. Keep the test PR unmerged — [SAFETY REQUIREMENT]. PR #3 must remain unmerged throughout the verification process. It must not be merged into "main" under any circumstances.
6. **Close the test PR after verification — [PENDING].** Once all observations are recorded in §4, close the test PR without merging. Optionally delete the throwaway branch only with explicit owner authorization.
7. **Record outcomes in §4.** Update §4 only with values directly observed during the procedure; retain `[PENDING]` or `[NOT VERIFIED]` for any check not actually executed.

---

## 4. Results

**Pre-correction PR inspection snapshot — verified before the next documentation commit.** Metadata observed at the pre-correction inspection snapshot `8b475e7de3f49ec7bcf335e6b6172946ae33cae8`: `GET /pulls/3` returned `state: "open"`, `merged: false`, `merged_at: null`, `head.ref: "test/branch-protection"`, `head.sha: 8b475e7de3f49ec7bcf335e6b6172946ae33cae8`, `base.ref: "main"`, `base.sha: ca1d5008d0f2ce181dbd2945aadce9b67893a2a8`, `commits: 6`, `changed_files: 1`, `additions: 130`, `deletions: 0` **[VERIFIED]** (snapshot-scoped). `CI` workflow run `52978462733` (run 15, event `pull_request`, `status: completed`, `conclusion: success`) is explicitly tied to `head_sha: 8b475e7de3f49ec7bcf335e6b6172946ae33cae8` and has three successful jobs: `frontend` `164031444680`, `lint` `164031444846`, `backend` `164031445027` **[VERIFIED]** for that snapshot. PR #3 was open and unmerged against `main` with only the documentation file changed; the verification exercise is NOT complete. After the next push, the new PR head and its CI must be independently verified on GitHub. Observed results are recorded below. **A. CI execution** and **B. Required-check configuration** are **[VERIFIED]**, and the **approval requirement blocking merge** is **[VERIFIED]** (earlier direct GitHub merge-view observation). **C. Missing/failing required-check enforcement** remains **[NOT VERIFIED]** — successful CI execution alone does not prove branch-protection enforcement, and no missing/failing-check experiment has been performed. Unresolved review conversation enforcement remains **[PENDING]**; stale approval dismissal and approval of the latest reviewable push remain **[NOT VERIFIED]** and outside the current scope.

| Check | Procedure step | Status | Evidence (PR / check-run / screenshot reference) |
|---|---|---|---|
| Test PR #3 opened against `main` with only the documentation file changed | §3 step 1 | **[VERIFIED]** (metadata observed at the pre-correction inspection snapshot) | `GET /pulls/3` at snapshot `8b475e7de3f49ec7bcf335e6b6172946ae33cae8` (`test/branch-protection` → `main`, base `ca1d5008d0f2ce181dbd2945aadce9b67893a2a8`, 6 commits, 1 changed file, +130/−0); `GET /pulls/3/files`: only `docs/engineering/pr-workflow/day-5-m1-branch-protection-verification.md` added (blob `6b8265d`, +130/−0) |
| A. CI execution: `backend`, `frontend`, and `lint` checks appear and each completes successfully | §3 step 2 (A) | **[VERIFIED]** for the pre-correction inspection snapshot | `CI` workflow run `52978462733` (run 15, `pull_request`, `completed`/`success`, `head_sha: 8b475e7de3f49ec7bcf335e6b6172946ae33cae8`): `frontend` id `164031444680`, `lint` id `164031444846`, `backend` id `164031445027` — all `status: completed`, `conclusion: success` |
| B. Required-check configuration: GitHub identifies `backend`, `frontend`, and `lint` as **Required** | §3 step 2 (B) | **[VERIFIED]** | PR #3 checks view displayed all three checks as Required; `GET /rules/branches/main` lists `required_status_checks` contexts `backend`, `frontend`, `lint` |
| C. Enforcement: GitHub blocks merging when a required check is missing or failing | Not tested by §3; no missing/failing-check experiment performed | **[NOT VERIFIED]** | — |
| Approval requirement blocking merge (at least one approving review missing) | §3 step 3 | **[VERIFIED]** | Earlier direct GitHub merge-view observation on PR #3: GitHub blocked merging because at least one approving review was missing; at the pre-correction inspection snapshot `8b475e7de3f49ec7bcf335e6b6172946ae33cae8`, `GET /pulls/3/reviews` returned `[]` (no approving review) |
| Merge blocked by an unresolved review conversation | §3 step 4 | **[PENDING]** | No unresolved-conversation experiment performed; at the pre-correction inspection snapshot, `GET /pulls/3/comments` and `GET /issues/3/comments` returned `[]` |
| Test PR closed without merging | §3 step 6 (step 5 is a **[SAFETY REQUIREMENT]**) | **[PENDING]** — PR #3 was still open at the pre-correction inspection snapshot | `GET /pulls/3` at snapshot `8b475e7de3f49ec7bcf335e6b6172946ae33cae8`: `state: "open"`, `merged: false`, `merged_at: null`; post-push state to be independently verified |
| Dismiss stale approvals | Outside current verification scope; configuration **[OWNER-VERIFIED]** only | **[NOT VERIFIED]** | `GET /rules/branches/main`: `dismiss_stale_reviews_on_push: true` (configuration only) |
| Approval of the latest reviewable push | Outside current verification scope; configuration **[OWNER-VERIFIED]** only | **[NOT VERIFIED]** | `GET /rules/branches/main`: `require_last_push_approval: true` (configuration only) |
| Block force pushes, restrict deletions, merge-only, no bypass actors | Configuration **[OWNER-VERIFIED]**; no destructive experiment performed | **[NOT VERIFIED]** (empirical) | `GET /rules/branches/main` (`deletion`, `non_fast_forward`, `allowed_merge_methods: ["merge"]`) and `GET /rulesets/30975644` (no `bypass_actors` entries) — configuration only |

---

## 5. Limitations and safety boundaries

- **No application code changes:** the test PR must not modify application code, dependencies, tests, or `.github/workflows/ci.yml`. It exists solely to exercise ruleset enforcement.
- **No GitHub ruleset changes:** do not create, edit, disable, or delete `Protect main` or any other GitHub ruleset or repository setting.
- **No bypass or force-push experiments:** do not attempt to bypass the ruleset, force-push, delete `main`, test admin bypass, or push directly to `main`. Rules 4, 5, 8, 9, 10, and 11 remain configuration-**[OWNER-VERIFIED]** only; their empirical enforcement is **[NOT VERIFIED]**.
- **No merge into `main`:** **[SAFETY REQUIREMENT]** — PR #3 must never be merged; the test PR is to be closed without merging under every outcome.
- **No fabricated results:** unverified in-scope empirical rows in §4 stay **[PENDING]** until directly observed; out-of-scope rows stay **[NOT VERIFIED]**. Passing CI checks or an active ruleset configuration is not evidence of enforcement — successful CI execution alone does not prove branch-protection enforcement, and required-check configuration alone does not prove missing/failing-check enforcement.

---

## 6. Git safety state

### Initial baseline (historical pre-PR baseline — not current)

- Baseline branch `test/branch-protection`; HEAD `ca1d5008d0f2ce181dbd2945aadce9b67893a2a8` (`ca1d500 Merge pull request #2 from priyankasaini3927/ci/pr-workflows`); local tracking `## test/branch-protection...origin/main`; tracked working tree clean before this document was created.
- Only `docs/engineering/pr-workflow/day-5-m1-branch-protection-verification.md` was added (untracked, not staged or committed at that time). All 10 pre-existing untracked review artifacts (`Backend/full-test-results.txt`, `full-test-results.txt`, `m10-diff.txt`, `m5-source-review.txt`, `m9-api-diff.txt`, `m9-schema-diff.txt`, `p4-contract-review.txt`, `staged-review.patch`, `tmp-trace.txt`, `unstaged-review.patch`) were preserved.
- At that historical baseline, no existing file was modified; nothing staged, committed, pushed, stashed, reset, checked out, or cleaned; no PR created or closed; no GitHub setting or ruleset changed.

### 1. Last verified remote snapshot — Pre-correction PR inspection snapshot — verified before the next documentation commit (`8b475e7de3f49ec7bcf335e6b6172946ae33cae8`)

- **Inspection snapshot HEAD SHA:** `8b475e7de3f49ec7bcf335e6b6172946ae33cae8` (`8b475e7`), commit `docs(ci): reconcile branch protection verification evidence`. At this pre-correction inspection, branch `test/branch-protection`, upstream `origin/test/branch-protection`, local HEAD and `origin/test/branch-protection` both equaled `8b475e7de3f49ec7bcf335e6b6172946ae33cae8`, and `git ls-remote --heads origin` showed `refs/heads/test/branch-protection` = `8b475e7de3f49ec7bcf335e6b6172946ae33cae8`.
- **Upstream synchronization at the snapshot:** ahead/behind `0 0` (`git rev-list --left-right --count HEAD...@{upstream}`).
- **Tracked working-tree state at the verified preflight:** clean (`git diff --stat` and `git diff --cached --stat` empty; nothing staged); `git status --porcelain=v1 -uall` listed only the 10 untracked review artifacts below. The current uncommitted local correction described in §6(2) was made after that preflight.
- **Pushed PR documentation at the snapshot:** `docs/engineering/pr-workflow/day-5-m1-branch-protection-verification.md` at `8b475e7de3f49ec7bcf335e6b6172946ae33cae8` is the pushed PR #3 documentation (blob `6b8265d`); the earlier §2 Rule 1 / §6 clarification edits and the previous consolidated audit correction (status-label wording, §2/§4 evidence citations and consistency, §3 chronology, §6 state separation) are included in this pushed commit, not pending uncommitted or unpushed local edits at the snapshot.
- **CI evidence for the snapshot:** `CI` workflow run `52978462733` (run 15, event `pull_request`, `status: completed`, `conclusion: success`, `head_sha: 8b475e7de3f49ec7bcf335e6b6172946ae33cae8`) with three successful jobs: `frontend` id `164031444680`, `lint` id `164031444846`, `backend` id `164031445027` — all `status: completed`, `conclusion: success`.
- **10 pre-existing untracked review artifacts — preserved and untouched:** `Backend/full-test-results.txt`, `full-test-results.txt`, `m10-diff.txt`, `m5-source-review.txt`, `m9-api-diff.txt`, `m9-schema-diff.txt`, `p4-contract-review.txt`, `staged-review.patch`, `tmp-trace.txt`, `unstaged-review.patch`.
- **PR #3 metadata observed at the pre-correction inspection snapshot:** `GET /pulls/3` returned `state: "open"`, `merged: false`, `merged_at: null`, `head.ref: "test/branch-protection"`, `head.sha: 8b475e7de3f49ec7bcf335e6b6172946ae33cae8`, `base.ref: "main"`, `base.sha: ca1d5008d0f2ce181dbd2945aadce9b67893a2a8`, `commits: 6`, `changed_files: 1`, `additions: 130`, `deletions: 0`. PR #3 was open and unmerged at this snapshot; no merge, closure, branch deletion, force push, bypass experiment, or GitHub ruleset/repository-setting change was performed.

### 2. Current local documentation correction (distinct from the last verified remote snapshot)

- This single documentation-only correction to `docs/engineering/pr-workflow/day-5-m1-branch-protection-verification.md` (labelling all `8b475e7de3f49ec7bcf335e6b6172946ae33cae8` metadata and CI evidence as a pre-correction PR inspection snapshot, distinguishing snapshot evidence from post-push verification, and updating §2/§3/§4/§6 wording accordingly) exists only as an **unstaged, uncommitted, unpushed** working-tree modification on top of pushed snapshot HEAD `8b475e7de3f49ec7bcf335e6b6172946ae33cae8`, awaiting owner review. It is **not** part of pushed PR #3 commit `8b475e7`; `git status --short --branch` shows ` M docs/engineering/pr-workflow/day-5-m1-branch-protection-verification.md` plus the same 10 untouched untracked artifacts.
- The earlier §2 Rule 1 / §6 clarification edits and previous consolidated audit correction are **not** part of this uncommitted change: they were already pushed in `8b475e7de3f49ec7bcf335e6b6172946ae33cae8` (`docs(ci): reconcile branch protection verification evidence`).

### 3. Post-push verification still required

- **Because this verification document is part of PR #3, committing and pushing a documentation correction changes the PR head and may change its metadata and CI run. Therefore, the metadata and CI evidence recorded here identify a specific inspected commit snapshot, not a claim about the PR state after a subsequent push. After the next push, the new PR head and its CI must be independently verified on GitHub.**
- Re-inspect on GitHub after the next push: the new PR head SHA, commit count, changed-file count, additions/deletions, and the new `CI` workflow run and job IDs/conclusions for that head; re-check that PR #3 remains open and unmerged against `main`, and re-evaluate the ruleset configuration and all verification statuses (A/B/C, approval requirement, unresolved conversation, stale/latest-push approval, and other rules) against the new head. No future SHA, commit count, additions, or CI run ID is invented here.

### Historical superseded evidence (`972ea078d87756e4ddb0955fbd3e9e7572d7845b` — not PR metadata or CI evidence for the pre-correction snapshot or any later push)

- At the earlier pushed HEAD `972ea078d87756e4ddb0955fbd3e9e7572d7845b` (`docs(ci): clarify ruleset target and git state`), PR #3 metadata was `commits: 5`, `changed_files: 1`, `additions: 122`, `deletions: 0` with documentation blob `25e4d68`, and `CI` workflow run `52976510841` check-runs were `backend` id `164024987069`, `frontend` id `164024986491`, and `lint` id `164024987175` (all `completed`/`success`).
- All values in this subsection are historical/superseded only and must not be read as PR metadata or as CI evidence for the pre-correction inspection snapshot `8b475e7de3f49ec7bcf335e6b6172946ae33cae8` or any later push.

### Historical preflight snapshot (`d60fa0f905ef56e03d56214aeb47e8193fa377bd` — superseded, not current Git state)

- At that earlier read-only inspection: branch `test/branch-protection`, upstream `origin/test/branch-protection`, HEAD `d60fa0f905ef56e03d56214aeb47e8193fa377bd` (`docs(ci): align branch protection verification results`), ahead/behind `0 0`, clean tracked working tree with nothing staged, and the same 10 untracked review artifacts preserved. `git ls-remote --heads origin` showed `refs/heads/test/branch-protection` = `d60fa0f905ef56e03d56214aeb47e8193fa377bd`, `refs/heads/main` = `ca1d5008d0f2ce181dbd2945aadce9b67893a2a8`, and `refs/heads/ci/pr-workflows` = `ff40fbf6147fd2a0dd09d77234d32041f516b4d3`.
- This snapshot is recorded for historical traceability only and has been superseded by the last verified remote snapshot `8b475e7de3f49ec7bcf335e6b6172946ae33cae8` (`8b475e7`) documented above, which itself must be re-verified after the next push.
