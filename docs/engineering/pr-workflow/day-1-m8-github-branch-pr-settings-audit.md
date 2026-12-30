# Codevanta Day 1 — M8: GitHub Branch and PR Settings Audit

**Repository:** `priyankasaini3927/Codevanta` (public, personal-user-owned, not a fork, not archived)
**Audit type:** strictly read-only GitHub REST API inspection; only this single report is created
**Scope:** current branch and PR settings relevant to the planned GitHub Flow PR process

---

## 1. Audit scope, method, and Git baseline

### Git safety baseline (before audit)

- Local branch: `main`; HEAD: `ba9a9b632ab4edf360283f22b2ba8f024fb420f6` (`ba9a9b6 docs(ci): audit lint and formatting configuration`)
- `origin`: `https://github.com/priyankasaini3927/Codevanta.git` (fetch/push)
- `git ls-remote origin refs/heads/main` = `ba9a9b632ab4edf360283f22b2ba8f024fb420f6` (local `main` in sync with remote `main`)
- `git status --short --branch`:

```text
## main...origin/main
?? Backend/full-test-results.txt
?? full-test-results.txt
?? m10-diff.txt
?? m5-source-review.txt
?? m9-api-diff.txt
?? m9-schema-diff.txt
?? p4-contract-review.txt
?? staged-review.patch
?? tmp-trace.txt
?? unstaged-review.patch
```

All 10 pre-existing untracked review artifacts and the committed M1–M7 reports are preserved.

### Method (read-only API inspection)

- Authenticated with GitHub CLI (`gh auth status` → github.com account `priyankasaini3927` via keyring; token scopes `gist`, `read:org`, `repo`, `workflow`; repository permission `admin: true`). Token value was **not** printed or stored.
- Read-only `gh api` GET requests to `repos/priyankasaini3927/Codevanta` (metadata), `/branches`, `/branches/main/protection`, `/rulesets`, `/rules/branches/main`, `/collaborators`, `/teams`, `/contents/{.github/CODEOWNERS,CODEOWNERS,docs/CODEOWNERS}`, `/pulls`, `/tags`, `users/priyankasaini3927`, `/actions/permissions`, and `/actions/permissions/workflow`.
- Local read-only checks: `git remote -v`, `git branch --show-current`, `git rev-parse HEAD`, `git log -1 --oneline`, `git ls-remote origin refs/heads/main`, `git ls-files` (CODEOWNERS), `Test-Path .github`.
- **Not executed:** any `gh api -X POST/PATCH/PUT/DELETE`, `gh repo edit`, `gh pr create`, `git branch`, `git push`, or any settings/permission change. No local file was modified before the audit findings were established.
- **Verification principle:** where an endpoint returned an explicit state (e.g. `protected: false`, HTTP 404 "Branch not protected", `[]`), the setting is reported as **verified not configured**; where GitHub exposes no REST endpoint for a setting, it is reported as **unavailable/unverified**, never assumed disabled.

---

## 2. Verified settings summary (all 10 requested areas)

| # | Area | API evidence | Verified setting |
|---|---|---|---|
| 1 | Default branch | `GET /repos/...` → `"default_branch": "main"` | **`main`** |
| 2 | Existing branches & protection/rulesets | `GET /branches` → only `main`, `"protected": false`; `GET /branches/main/protection` → HTTP 404 `"Branch not protected"`; `GET /rulesets` → `[]`; `GET /rules/branches/main` → `[]` | **1 branch (`main`); no classic branch protection and no rulesets** |
| 3 | Required PR approvals | Same as #2: no protection/ruleset object exists | **None configured on `main`** (verified) |
| 4 | Required status checks | Same as #2: no `required_status_checks` object exists | **None configured on `main`** (verified) |
| 5 | Conversation-resolution requirements | Same as #2: no `required_conversation_resolution` setting exists | **Not configured on `main`** (verified) |
| 6 | Force-push & branch-deletion restrictions | Same as #2: no `allow_force_pushes` / `allow_deletions` restrictions exist | **No restrictions on `main`** (verified) |
| 7 | Merge methods allowed | `GET /repos/...` → `allow_squash_merge: true`, `allow_merge_commit: true`, `allow_rebase_merge: true`, `allow_auto_merge: false`, `allow_update_branch: false` | **Squash, merge commit, and rebase all allowed**; auto-merge off; "always suggest updating PR branches" off |
| 8 | Auto-delete merged branches | `GET /repos/...` → `"delete_branch_on_merge": false` | **Disabled** (verified) |
| 9 | CODEOWNERS & reviewer configuration | `GET /contents/.github/CODEOWNERS`, `/CODEOWNERS`, `/docs/CODEOWNERS` → all HTTP 404; `git ls-files` → 0 CODEOWNERS; `GET /teams` → `[]`; `GET /collaborators` → 2 users | **CODEOWNERS and teams verified absent; UI-level automatic reviewer assignment unavailable/unverified** |
| 10 | Permissions relevant to PR review/merge | `GET /repos/...` → `permissions: {admin, maintain, pull, push, triage: true}` for authenticated account; `GET /collaborators` (see §3) | **2 collaborators: 1 admin, 1 write (`push`+`triage`); no org teams** |

---

## 3. Detailed findings with evidence

### Default branch and branch inventory
- `default_branch: "main"`; `GET /branches` returns exactly one branch: `{"name": "main", "protected": false}`.
- No feature branches, release branches, or tags exist on the remote (`GET /tags` → `[]` / length 0; `GET /pulls` → `[]` open PRs).
- Owner `users/priyankasaini3927` → `{"login": "priyankasaini3927", "type": "User"}`: a personal account, so **no organization-level rulesets or org teams** apply.

### Branch protection and rulesets (verified absent on `main`)
- `GET /repos/priyankasaini3927/Codevanta/branches/main/protection` → HTTP **404**, body `{"message": "Branch not protected", ...}`.
- `GET /repos/priyankasaini3927/Codevanta/rulesets` → `[]`; `GET /repos/priyankasaini3927/Codevanta/rules/branches/main` → `[]`.
- Consequently the following are **verified not configured** (not merely "uninspectable"): required approving review count, dismissal of stale approvals, "require approval of the most recent reviewable push", required status checks (including strict up-to-date branches), required conversation resolution, required linear history, required signed commits, enforce-admins, allow-force-pushes restriction, allow-deletions restriction, and lock-branch. Any collaborator with `push` can push directly to `main` and force-push/delete it.

### Merge and PR-branch options (verified repository fields)
| Field | Value | Meaning for GitHub Flow |
|---|---|---|
| `allow_squash_merge` | `true` | Squash merging available |
| `allow_merge_commit` | `true` | Merge-commit (non-linear) merging available |
| `allow_rebase_merge` | `true` | Rebase merging available |
| `allow_auto_merge` | `false` | Auto-merge after required checks/approvals unavailable until enabled |
| `allow_update_branch` | `false` | "Always suggest updating pull request branches" off |
| `delete_branch_on_merge` | `false` | Head branches persist after merge; PR authors must delete manually |

### CODEOWNERS, teams, and reviewer configuration
- CODEOWNERS absent at all three standard locations (`.github/CODEOWNERS`, `CODEOWNERS`, `docs/CODEOWNERS`: HTTP 404 each); local `git ls-files` confirms no tracked CODEOWNERS; local `.github/` directory is missing.
- `GET /teams` → `[]`.
- `GET /collaborators` (paginated):
  - `priyankasaini3927` → `{"admin": true, "maintain": true, "pull": true, "push": true, "triage": true}` (repo owner/admin)
  - `swagatikasamal0744-bit` → `{"admin": false, "maintain": false, "pull": true, "push": true, "triage": true}` (write access; can push, open/approve PRs, and merge into `main` with current settings)
- No sensitivity-based CODEOWNERS rules, no required CODEOWNERS review, and no team-based reviewer assignment exist.

### Supplementary Actions context (relevant to future required status checks)
- `GET /actions/permissions` → `{"enabled": true, "allowed_actions": "all", "sha_pinning_required": false}`.
- `GET /actions/permissions/workflow` → `{"default_workflow_permissions": "read", "can_approve_pull_request_reviews": false}` (GITHUB_TOKEN cannot approve PR reviews).
- No `.github/workflows/` exists locally (M2), so there are currently **no status checks to require**.

---

## 4. Unavailable or unverified settings (explicit separation)

Do **not** treat these as disabled:

1. **Automatic reviewer assignment / "Suggest reviewers" UI toggle** — GitHub exposes no REST endpoint for per-repository auto-assignment; **unavailable/unverified**. No CODEOWNERS file is verified absent, but that does not prove whether UI-level reviewer suggestions are on or off.
2. **PR-specific defaults** (allow edits by maintainers, allow edits from maintainers when PR opened from fork, merge-method UI availability per fork) — these are per-PR or UI-only settings; **unavailable/unverified** with zero open PRs.
3. **Future branch-protection fields that do not exist because protection is absent** — e.g. exact numeric approving-review count, specific required check names, or administrator inclusion toggles. Their *values* cannot be inspected because no protection/ruleset object exists; what is verified is that **no such requirements are in force** on `main`.
4. **Secret scanning, push protection, Dependabot alerts, and deployment protection rules** — outside the requested scope and **not inspected**; no claim is made about their state.

---

## 5. Gaps and implications for the planned GitHub Flow PR workflow

The repository currently has **no enforced PR workflow**: `main` is unprotected, all three merge methods are allowed, auto-delete of merged branches is off, no CODEOWNERS or required reviewers exist, and no CI status checks exist (M2, M6, M7).

| Planned GitHub Flow requirement | Current state | Implication |
|---|---|---|
| Feature branches off `main`, PR back into `main` | Technically possible; `main` is default and only branch | Works, but unreviewed direct pushes to `main` are also permitted |
| Required peer review / approvals | No approval requirement; 2 write collaborators (`priyankasaini3927`, `swagatikasamal0744-bit`) | PRs can be merged without approval; GitHub PR authors cannot approve their own PRs, so with 2 write collaborators the other account can provide peer approval (requiring 1 approving review enforces that) |
| Required CI status checks | None configured; no workflows exist (M2) | Lint/build/test gates from M3–M7 are not enforced; status checks must first exist as Actions workflows before being made required |
| Conversation resolution | Not configured | Unresolved review threads do not block merge |
| No force-push / no branch deletion | No restrictions on `main` | `main` history can be rewritten or deleted by any writer |
| Merge strategy consistency | Squash, merge commit, and rebase all enabled | Inconsistent merge history possible; align with the approved merge-commits workflow by retaining `allow_merge_commit: true` and disabling squash and rebase merging |
| Cleanup after merge | `delete_branch_on_merge: false`, `allow_update_branch: false` | Merged head branches accumulate; PR branches are not auto-suggested for update |
| CODEOWNERS / automatic reviewers | No CODEOWNERS, no teams | No ownership-based review routing for `Backend/`, `src/`, or CI config |

**Admin caveat:** with only one admin (`priyankasaini3927`) and one write collaborator, enabling "Include administrators" in branch protection enforces rules on the admin too; otherwise the admin can bypass. GitHub branch protection/rulesets also allow bypass roles/actors if configured — verify those when applying settings.

---

## 6. Smallest configuration changes to enable the planned workflow (recommendations only — none applied)

These are decisions for the repository owner; **no settings were changed**:

1. Enable branch protection or a ruleset on `main`: require 1 approving review, require conversation resolution, require status checks (once Actions jobs exist: frontend lint/build from M5/M6/M7 and backend Ruff/Bandit/pytest from M3/M4/M7), disallow force pushes and deletions, and decide "Include administrators".
2. Align merge methods with the previously approved merge-commits workflow: retain `allow_merge_commit: true` and disable `allow_squash_merge` and `allow_rebase_merge`; consider enabling `allow_auto_merge` and `allow_update_branch`.
3. Enable `delete_branch_on_merge: true` for automatic head-branch cleanup.
4. Optionally add `.github/CODEOWNERS` (e.g., owners for `Backend/`, `src/`, `.github/workflows/`) and decide whether UI-level reviewer suggestions should be enabled (not inspectable via API).
5. Keep `actions/permissions/workflow.can_approve_pull_request_reviews: false` (already false) so CI cannot satisfy approval requirements.

---

## 7. Explicit verification status

| Item | Status | Evidence |
|---|---|---|
| Default branch | **Verified** | `GET /repos/...` → `default_branch: "main"` |
| Branch list | **Verified** | `GET /branches` → only `main`, `protected: false` |
| Branch protection / rulesets | **Verified absent** | `GET /branches/main/protection` → 404 "Branch not protected"; `GET /rulesets` → `[]`; `GET /rules/branches/main` → `[]` |
| Required approvals, status checks, conversation resolution, force-push/deletion restrictions | **Verified not configured on `main`** | No protection/ruleset object exists |
| Merge methods, auto-merge, branch update suggestion, auto-delete | **Verified** | `GET /repos/...` boolean fields (§3) |
| CODEOWNERS, teams, collaborators | **Verified** | 404 on 3 CODEOWNERS paths + `git ls-files`; `GET /teams` → `[]`; `GET /collaborators` → 2 users |
| Actions permissions (supplementary) | **Verified** | `GET /actions/permissions` and `/actions/permissions/workflow` |
| UI-only reviewer suggestion / per-PR defaults | **Unavailable / unverified** | No REST endpoint; 0 open PRs |
| Signature verification / Dependabot / secret scanning | **Not inspected (out of scope)** | No claim made |

---

## 8. Final audit verdict

**Verdict: the repository is a public, single-branch (`main`) personal-account repo with an entirely open PR configuration — no branch protection, no rulesets, no required approvals/status checks/conversation resolution, no force-push or deletion restrictions, all three merge methods enabled, auto-merge/branch-update-suggestion/auto-delete disabled, and no CODEOWNERS or teams.** Two collaborators exist (`priyankasaini3927` admin; `swagatikasamal0744-bit` write), and `GITHUB_TOKEN` cannot approve PR reviews. These are verified API facts. No settings were modified, no branch or PR was created, and no local files other than this report were touched; UI-only settings are explicitly marked unavailable/unverified rather than assumed disabled.

---

## 9. Final Git safety state (after audit)

- Local branch: `main`; HEAD: `ba9a9b632ab4edf360283f22b2ba8f024fb420f6`
- `git status --short --branch`:

```text
## main...origin/main
?? Backend/full-test-results.txt
?? docs/
?? full-test-results.txt
?? m10-diff.txt
?? m5-source-review.txt
?? m9-api-diff.txt
?? m9-schema-diff.txt
?? p4-contract-review.txt
?? staged-review.patch
?? tmp-trace.txt
?? unstaged-review.patch
```

Only `docs/engineering/pr-workflow/day-1-m8-github-branch-pr-settings-audit.md` was added (shown as `?? docs/` by Git). All 10 pre-existing untracked review artifacts are untouched; no GitHub setting, permission, branch, PR, or commit was created or changed.
