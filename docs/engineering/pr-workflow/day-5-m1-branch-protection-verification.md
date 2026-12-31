# Codevanta Day 5 — M1: Branch Protection Verification

**Document type:** Verification procedure and pending results record (documentation only; **no enforcement test executed**)
**Repository:** `D:\Codevanta` (`priyankasaini3927/Codevanta`)
**Baseline:** branch `test/branch-protection`, HEAD `ca1d5008d0f2ce181dbd2945aadce9b67893a2a8` (`ca1d500 Merge pull request #2 from priyankasaini3927/ci/pr-workflows`); local tracking `## test/branch-protection...origin/main`; tracked working tree clean; 10 pre-existing untracked review artifacts preserved
**Status:** **[PENDING]** — the active ruleset `Protect main` has been created and verified active by the repository owner, but every empirical enforcement check in §4 remains untested at the time this document is written

**Status labels used throughout:** **[VERIFIED]** = directly verified in tracked source, local read-only Git inspection, or read-only GitHub API inspection with exact citations; **[OWNER-VERIFIED]** = configuration reported as verified active by the repository owner; **[PENDING]** = empirical check has not yet been performed and no pass/fail claim is made; **[PROPOSED]** = procedure step recommended in this document, not yet executed. No enforcement result is claimed anywhere in this document.

---

## 1. Objective and scope

Provide a precise, repeatable procedure to empirically verify that the active GitHub ruleset `Protect main` enforces the required PR, approval, conversation-resolution, status-check, and merge restrictions on the default branch `main`.

**In scope:** the exact ruleset configuration under test (§2), the test-PR verification sequence (§3), a results matrix whose empirical entries remain `[PENDING]` until observed (§4), and explicit safety limits (§5).

**Out of scope:** modifying application code, dependencies, CI workflow, or existing documentation; changing GitHub rulesets or repository settings; bypass or force-push experiments; merging the test PR into `main`; staging, committing, pushing, creating PRs, or switching branches as part of this documentation task. This document records a procedure; it does **not** execute it.

---

## 2. Ruleset configuration being tested

**Target:** `main` (default branch). **Ruleset:** `Protect main` — **[OWNER-VERIFIED]** active; empirical enforcement **[PENDING]**.

| # | Rule | Expected enforcement | Result |
|---|---|---|---|
| 1 | Target branch | `main` | **[PENDING]** |
| 2 | Pull request required | Changes to `main` must arrive through a pull request | **[PENDING]** |
| 3 | One approving review | Merge blocked until at least 1 approving review | **[PENDING]** |
| 4 | Dismiss stale approvals | Approvals dismissed on new reviewable pushes | **[PENDING]** |
| 5 | Require approval of latest reviewable push | Approval must apply to the head commit of the PR | **[PENDING]** |
| 6 | Require conversation resolution | Merge blocked while any review conversation is unresolved | **[PENDING]** |
| 7 | Required status checks | `backend`, `frontend`, `lint` must be reported and pass | **[PENDING]** |
| 8 | Block force pushes | Force pushes to `main` rejected | **[PENDING]** |
| 9 | Restrict deletions | Deletion of `main` rejected | **[PENDING]** |
| 10 | Merge method | Merge strategy restricted to merge commit only | **[PENDING]** |
| 11 | Bypass actors | No bypass actors permitted | **[PENDING]** |

The three required check names correspond to the literal job names `backend`, `frontend`, and `lint` in `.github/workflows/ci.yml` **[VERIFIED]**.

---

## 3. Verification procedure [PROPOSED — not yet executed]

1. **Open a test PR targeting `main`.** Use a dedicated throwaway branch (for example `test/branch-protection`) created from `ca1d500`. The test PR must **not modify application code**; if a file change is required to open a PR, use only a documentation-only change approved by the owner. Record the PR number, head SHA, and base SHA.
2. **Confirm the three required checks are reported and pass.** In the PR checks section, verify that `backend`, `frontend`, and `lint` appear as required status checks, observe each run to completion, and confirm all three pass. Record check-run IDs and conclusions.
3. **Confirm GitHub blocks merging without the required approval.** With checks passing and no approving review, confirm the merge button is disabled / merge is blocked by the 1-approving-review requirement. Do not seek approval from the PR author.
4. **Confirm unresolved review conversations block merging.** After obtaining the required approval, start a review conversation on the test PR and leave it unresolved. Confirm GitHub continues to block merging due to unresolved conversations. Do not resolve the conversation until the observation is recorded.
5. **Do not merge the test PR.** At no point may the test PR be merged into `main`.
6. **Close the test PR after verification.** Once all observations are recorded in §4, close the test PR without merging. Optionally delete the throwaway branch only with explicit owner authorization.
7. **Record outcomes in §4.** Replace `[PENDING]` only with values directly observed during the procedure; retain `[PENDING]` for any check not actually executed.

---

## 4. Results

**All empirical checks below are `[PENDING]`. Enforcement has NOT been tested yet; no pass/fail result is claimed.**

| Check | Procedure step | Status | Evidence (PR / check-run / screenshot reference) |
|---|---|---|---|
| Test PR opened against `main` without application-code changes | §3 step 1 | **[PENDING]** | — |
| `backend` required check reported and passed | §3 step 2 | **[PENDING]** | — |
| `frontend` required check reported and passed | §3 step 2 | **[PENDING]** | — |
| `lint` required check reported and passed | §3 step 2 | **[PENDING]** | — |
| Merge blocked without the required approving review | §3 step 3 | **[PENDING]** | — |
| Merge blocked by an unresolved review conversation | §3 step 4 | **[PENDING]** | — |
| Test PR closed without merging | §3 steps 5–6 | **[PENDING]** | — |
| Dismiss stale approvals / latest reviewable push | Optional follow-up, not in the §3 sequence | **[PENDING]** | — |
| Block force pushes, restrict deletions, merge-only, no bypass actors | Configuration **[OWNER-VERIFIED]**; no destructive experiment performed | **[PENDING]** (empirical) | — |

---

## 5. Limitations and safety boundaries

- **No application code changes:** the test PR must not modify application code, dependencies, tests, or `.github/workflows/ci.yml`. It exists solely to exercise ruleset enforcement.
- **No GitHub ruleset changes:** do not create, edit, disable, or delete `Protect main` or any other GitHub ruleset or repository setting.
- **No bypass or force-push experiments:** do not attempt to bypass the ruleset, force-push, delete `main`, test admin bypass, or push directly to `main`. Rules 4, 8, 9, 10, and 11 remain configuration-verified only.
- **No merge into `main`:** the test PR must be closed without merging under every outcome.
- **No fabricated results:** every empirical row in §4 stays `[PENDING]` until the procedure is actually executed and observed; passing local CI or an active ruleset configuration is not evidence of enforcement.

---

## 6. Git safety state

- Baseline branch `test/branch-protection`; HEAD `ca1d5008d0f2ce181dbd2945aadce9b67893a2a8`; tracked working tree clean before this document was created.
- Only `docs/engineering/pr-workflow/day-5-m1-branch-protection-verification.md` is added (untracked, not staged or committed). All 10 pre-existing untracked review artifacts (`Backend/full-test-results.txt`, `full-test-results.txt`, `m10-diff.txt`, `m5-source-review.txt`, `m9-api-diff.txt`, `m9-schema-diff.txt`, `p4-contract-review.txt`, `staged-review.patch`, `tmp-trace.txt`, `unstaged-review.patch`) remain untouched.
- No existing file was modified; nothing staged, committed, pushed, stashed, reset, checked out, or cleaned; no PR created or closed; no GitHub setting or ruleset changed.
