# Codevanta Day 1 — M9: Required CI Checks and Exact Names Audit

**Repository:** `D:\Codevanta` (`priyankasaini3927/Codevanta`)
**Audit type:** strictly read-only source inspection plus read-only GitHub API GET; only this single report is created
**Scope:** exact proposed GitHub Actions workflow/job/check-run names for the three approved CI categories (`backend`, `frontend`, `lint`), their commands, runtimes, working directories, environment/secrets, MySQL treatment, independence, name-collision avoidance, and verification limits
**Critical status:** **no GitHub Actions workflow exists**, so **no check-run name in this report is verified** — every name below is a *proposal* until a workflow runs and GitHub emits check runs

---

## 1. Git safety baseline and method

### Baseline before audit
- Branch: `main`; HEAD: `79c1aedff0caadb13c455c200c035df489bd4e6c` (M8 report committed)
- `origin`: `https://github.com/priyankasaini3927/Codevanta.git`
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

All 10 pre-existing untracked review artifacts and committed M1–M8 reports are preserved.

### Method
- **Reports read in full:** M2 (`.github/` / Actions state), M3 (backend deps / Python), M4 (pytest config / SQLite vs MySQL), M5 (frontend deps / Node), M6 (Vite build / env), M7 (Ruff / Bandit / ESLint gates), M8 (branch protection / collaborators / merge settings).
- **Source files re-verified directly:** `package.json:1-34`, `package-lock.json` (consulted via M5/M6 citations), `eslint.config.js:1-21`, `vite.config.js:6-11`, `src/services/api.js:1-12`, `.gitignore:1-50`, `Backend/requirements.txt:1-13`, `Backend/requirements-dev.txt:1-5`, `Backend/pyproject.toml:1-2`, `Backend/tests/conftest.py:1-56`, `Backend/tests/mysql_test_support.py:1-60`, `Backend/app/core/config.py:18-72,144-155,337-344`, `Backend/app/core/analysis_config.py:9,77-92`, `Backend/app/services/static_analysis_service.py:431-460`.
- **Read-only commands actually executed:** `git status --short --branch`, `git rev-parse HEAD`, `git branch --show-current`, `git ls-files .github` (empty), `git ls-files` (env/workflow pattern check), `Test-Path .github` (false), `node --version` (`v24.18.0`), `npm --version` (`11.16.0`), `gh api repos/priyankasaini3927/Codevanta/branches/main/protection` (HTTP 404 "Branch not protected"), `gh api repos/priyankasaini3927/Codevanta/rulesets` (`[]`).
- **Not executed:** no workflow creation, no `npm ci`/`npm run build`/`npm run lint`, no `pytest`, no `ruff`/`bandit`, no install, no GitHub mutation API, no secrets inspection, no branch/PR/commit changes. **No test, build, or lint pass status is claimed anywhere in this report.**

---

## 2. Approved workflow context (from the owner's requirements)

| Decision | Approved requirement | Repo evidence / current state |
|---|---|---|
| Required CI categories | Exactly three: **backend**, **frontend**, **lint** | None wired into CI today (M2 §3, §4); `.github/` missing |
| Backend | Python **3.14**, install `Backend/requirements-dev.txt`, run tests from `Backend/` | `Backend/requirements.txt:1` comment, `py314` invariant (`Backend/app/core/analysis_config.py:80,91-92`), local `.venv` 3.14.6 (M3 §2) |
| Frontend | Node.js **24**, `npm ci`, `npm run build` | No `engines`/`.nvmrc`; inferred from locked `engines.node` + local `v24.18.0` (M5 §3); `npm run build` → `vite build` (`package.json:8`) |
| Lint | Backend Ruff/Bandit + frontend ESLint per M7 §8 | `ruff==0.17.7`, `bandit==1.9.4` (`Backend/requirements.txt:3,11`), `eslint@10.16.0` (`package.json:28`); no CI invocation (M7 §8) |
| PR process | GitHub Flow, **one peer approval** | M8 §5: 2 write collaborators; GitHub bars PR authors from approving their own PRs; `main` currently unprotected (404 / `[]`) |
| Merge strategy | **Merge commits**; preserve individual microtask commits | M8 §6 aligned: retain `allow_merge_commit: true`, disable `allow_squash_merge` and `allow_rebase_merge`; merge commits retain PR commits (no squash) |

---

## 3. Which checks are genuinely required (determination 1)

Exactly **three** required status checks are justified by the approved requirements and existing manifests — one per approved category:

| # | Required check (proposed exact name) | Why genuinely required | What it protects |
|---|---|---|---|
| 1 | `backend` | Only automated verification of the 82 backend test modules / 1,392 `def test_` functions (M4 §2); no frontend command exercises Python | Regressions in API, workers, persistence, analysis engine, and auth |
| 2 | `frontend` | Only verification that `npm ci` + `vite build` produce a production bundle; no frontend test framework exists (M5 §5), so build is the sole frontend functional gate | Broken imports, Vite/Tailwind v4 build failures, lockfile desync |
| 3 | `lint` | Backend Ruff (`E4,E7,E9,F` default selection) + Bandit (`-ll`) + frontend ESLint (`eslint .`) per M7 §8; no formatter or type checker is configured | Syntax/undefined-name errors, medium/high security findings, ESLint errors |

**Not required for the first gate:**
- **Formatting checks** (`ruff format --check`, Prettier): no formatting standard or tool configured (M7 §6).
- **Type checking** (`mypy`, `pyright`): absent; 223 `# type: ignore` comments are inert (M7 §5).
- **MySQL integration tests as a required check:** see §9 — opt-in only, destructive, and needs a dedicated service/credential decision (M4 §5, §9).
- **Frontend unit tests:** no test framework, files, or script exist (M5 §5).

---

## 4. Proposed workflow and job names, and exact check-run names (determinations 2, 3, 10)

### Platform naming mechanics (GitHub Actions behavior — expected, not yet observed in this repo)

1. The workflow-level `name: CI` identifies the workflow (UI grouping/display label) in the GitHub Actions UI. A **check suite** is a separate GitHub object associated with a workflow run for a commit; do **not** claim that the check suite's name is simply the workflow name. The workflow-level `name:` is **not** the string entered in branch protection's "Required status checks" list — that context uses check-run names, not workflow UI grouping.
2. A job's explicit `name:` (or, if omitted, its `job_id`) becomes the **check-run name**, which is the exact string GitHub branch protection required status checks matches. The explicit job names `backend`, `frontend`, and `lint` are the **proposed check-run names to verify after the workflow runs**. The PR UI may display a workflow-grouped label such as `CI / backend`, while the check-run name itself is `backend`.
3. A `strategy.matrix` appends matrix values to the check-run name (e.g. `backend (3.14)`); a `workflow_call` reusable workflow emits the **caller's** job name, not the called workflow's job name.
4. Because no workflow has ever run in this repository, **none of these check-run names can yet be verified in branch protection or the Checks API**. They appear in the required-status-checks picker only after at least one workflow run with those jobs completes on a branch/PR.

### Single proposed workflow: `.github/workflows/ci.yml` (NOT created)

| Field | Proposed exact value | Kind |
|---|---|---|
| Workflow file | `.github/workflows/ci.yml` | Proposed path (does not exist) |
| Workflow `name:` | `CI` | Proposed workflow UI grouping name (not a check-suite name or required status check) |
| Trigger | `pull_request` (to `main`), optionally `push` to `main` and `workflow_dispatch` | Proposed; use `pull_request`, **not** `pull_request_target`, to avoid exposing secrets to untrusted fork code |
| Runner | `ubuntu-latest` (single OS, no matrix) | Proposed; Linux native bindings for Tailwind Oxide / Rolldown / Lightning CSS are locked in `package-lock.json` (M6 §4, §9) |
| Job 1 key / `name:` | `backend` / `name: backend` | **Proposed check-run name: `backend`** |
| Job 2 key / `name:` | `frontend` / `name: frontend` | **Proposed check-run name: `frontend`** |
| Job 3 key / `name:` | `lint` / `name: lint` | **Proposed check-run name: `lint`** |

**Required status checks to configure once the first run exists:** `backend`, `frontend`, `lint` (exact literal strings; no matrix suffix, no workflow-name prefix).

### Illustrative skeleton (documentation only — no file created)

```yaml
name: CI
on:
  pull_request:
    branches: [main]
jobs:
  backend:
    name: backend
    runs-on: ubuntu-latest
    steps:
      # checkout, setup-python 3.14
      - run: python -m pip install -r requirements-dev.txt
        working-directory: Backend
      - run: python -m pytest
        working-directory: Backend

  frontend:
    name: frontend
    runs-on: ubuntu-latest
    steps:
      # checkout, setup-node 24
      - run: npm ci
      - run: npm run build

  lint:
    name: lint
    runs-on: ubuntu-latest
    steps:
      # checkout, setup-python 3.14, setup-node 24
      - run: python -m pip install -r requirements-dev.txt
        working-directory: Backend
      - run: ruff check --no-cache .
        working-directory: Backend
      - run: bandit -r app -q -ll
        working-directory: Backend
      - run: npm ci
      - run: npm run lint
```

**Unverifiable today (determination 10):** the exact check-run strings `backend`, `frontend`, `lint`; whether GitHub renders any UI prefix/suffix differently for this account; Python 3.14 availability on the chosen runner image (M3 §5.4, §8: requires external verification at implementation time); and the pass/fail result of every command above. Branch protection currently returns HTTP 404 "Branch not protected" and rulesets `[]` (M8; re-verified read-only), so there is no required-checks list to inspect or match against.

---

## 5. Commands, working directories, and runtime versions (determinations 4, 5)

### Check `backend`
| Item | Exact value | Evidence |
|---|---|---|
| Runtime | Python **3.14** (`setup-python` with `python-version: '3.14'`) | `Backend/requirements.txt:1`, `Backend/app/core/analysis_config.py:80,91-92`, M3 §2/§7 |
| Working directory | `Backend/` | M4 §9.1; `Backend/tests/conftest.py:11-13` inserts `Backend/` on `sys.path`; `Backend/alembic.ini:8` uses `%(here)s/migrations` |
| Install | `python -m pip install -r requirements-dev.txt` | `Backend/requirements-dev.txt:1` includes `-r requirements.txt`; installs all 12 runtime pins + `pytest==9.2.0`, plus `ruff`/`bandit` on PATH (M3 §4, §7; M7 §2) |
| Test | `python -m pytest` | M4 §9; default `test_*.py` discovery (82 modules, 1,392 `def test_`, 317 parametrize); no `pytest.ini`/`addopts` |

Notes: do **not** add `-W error` (no warning policy configured) or `-n auto` (`pytest-xdist` not declared and unsafe with MySQL enabled; M4 §7, §9.6). `CODEVANTA_TEST_MYSQL_URL` must remain unset (§9).

### Check `frontend`
| Item | Exact value | Evidence |
|---|---|---|
| Runtime | Node.js **24** (`setup-node` with `node-version: '24'`; bundled npm handles lockfileVersion 3) | M5 §3/§6; local `v24.18.0` / npm `11.16.0`; strictest locked engine `^20.19.0 \|\| ^22.13.0 \|\| >=24` |
| Working directory | Repository root (`D:\Codevanta` / `${{ github.workspace }}`) | `package.json`, `package-lock.json`, `vite.config.js`, `index.html`, `src/` live at root (M5 §6, M6 §9) |
| Install | `npm ci` | `package-lock.json` lockfileVersion 3, 266 packages, exact root match, `resolved`+`integrity` (M5 §4); fails fast on desync |
| Build | `npm run build` → `vite build` | `package.json:8`; `vite.config.js:6-11` (React + Tailwind v4 plugins, default `dist/` output; M6 §3, §4) |

### Check `lint`
| Step | Exact command | Runtime | Working directory | Evidence |
|---|---|---|---|---|
| Backend install | `python -m pip install -r requirements-dev.txt` | Python 3.14 | `Backend/` | M7 §8 (installs `ruff==0.17.7`, `bandit==1.9.4`) |
| Backend Ruff | `ruff check --no-cache .` | Python 3.14 | `Backend/` | M7 §3, §8; default selection `E4,E7,E9,F`; loads `Backend/pyproject.toml:1-2`; `--no-cache` avoids unignored `.ruff_cache/` |
| Backend Bandit | `bandit -r app -q -ll` | Python 3.14 | `Backend/` | M7 §8; 105 files under `Backend/app/`; `-ll` = medium/high severity |
| Frontend install | `npm ci` | Node.js 24 | repo root | M7 §8; needed to install `eslint@10.16.0` + plugins |
| Frontend ESLint | `npm run lint` → `eslint .` | Node.js 24 | repo root | `package.json:9`; `eslint.config.js:1-21` (`**/*.{js,jsx}`, ignores `dist`); errors fail by default, warnings need `--max-warnings 0` (M7 §3, §8) |

**Design tradeoff:** a single `lint` job that installs both Python 3.14 and Node.js 24 duplicates `pip`/`npm ci` work from the other two jobs in exchange for exactly three required checks matching the three approved categories. Alternatives (owner decision): fold backend lint into `backend` and ESLint into `frontend` (2 required checks), or split into `lint-backend` + `lint-frontend` (4 required checks). Do not mix these alternatives with the names proposed in §4 without updating branch protection accordingly.

---

## 6. Required environment variables and secrets (determination 6)

| Variable / secret | Required for the 3 checks? | Evidence and treatment |
|---|---|---|
| `DATABASE_URL` | **No** for `python -m pytest`; **not injected** | `Backend/app/core/config.py:72,344` requires it at import, but `Backend/tests/conftest.py:17-22` unconditionally sets a safe dummy `mysql+pymysql://test_user:test_pass@localhost:3306/test_codevanta` **before** importing `app.*`, overriding any CI value (M4 §3, §9.3). No `Backend/.env` needed. Non-pytest steps (Alembic/worker) would require it, but none of the 3 checks invoke them directly. |
| `APP_ENV`, `DEBUG`, `SQL_ECHO` | **No** | Also hard-set by `Backend/tests/conftest.py:20-22`. |
| `CODEVANTA_TEST_MYSQL_URL` | **Must be unset** | Opt-in MySQL integration tests (`Backend/tests/mysql_test_support.py:21,51-56`); setting it triggers destructive scratch-DB tests (§9). |
| `VITE_API_BASE_URL` | **No** (optional build-time public value) | Only frontend env var (`src/services/api.js:5`), falls back to `http://localhost:8000/api/v1`; Vite substitutes it at build time (M6 §7). Not a secret; setting it changes the baked-in API/OAuth base URL (`src/services/authService.js:6`). Leave unset for lint/build verification unless a deployment URL is intentionally chosen (M5 §6.4). |
| GitHub App / OAuth / encryption secrets (`GITHUB_APP_ID`, `GITHUB_APP_PRIVATE_KEY_PATH`, `GITHUB_APP_WEBHOOK_SECRET`, `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET`, `TOKEN_ENCRYPTION_KEY`) | **No** | All default to `""` (`Backend/app/core/config.py:28-44`); pytest default suite uses mocked/faked HTTP clients (M4 §9.4). Do not inject dummy `TOKEN_ENCRYPTION_KEY` — `config.py:144-155` validates it as a Fernet key when set. No `.env.example` exists; `Backend/.env` was not inspected (M2 §5). |
| `GITHUB_TOKEN` | **Automatic only** | GitHub supplies it to Actions; repository default is `default_workflow_permissions: read` and `can_approve_pull_request_reviews: false` (M8 §3), which is correct for checkout on same-repo `pull_request` events. **No custom secrets are required for the three checks.** |

**Secret-hygiene implication:** using `pull_request` (not `pull_request_target`) with the default read-only token avoids exposing any repository secrets to PR code, which matters for a public personal repo with two write collaborators (M8 §3).

---

## 7. MySQL integration-test treatment (determination 7)

**Recommended treatment for the initial required gate: exclude by leaving `CODEVANTA_TEST_MYSQL_URL` unset.**

- `Backend/tests/mysql_test_support.py:21,49-56`: `mysql_scratch_url()` calls `pytest.skip(...)` when the variable is unset, so `python -m pytest` from `Backend/` runs the SQLite-only suite while `test_mysql_test_support.py` still exercises the guard behavior via `monkeypatch.setenv` (M4 §6, §9.4).
- **No `mysql` pytest marker is registered** (M4 §6: 0 custom markers; no `pytest.ini`/`[tool.pytest.ini_options]`), so `-m "not mysql"` is **not** a valid way to deselect them; the env-var gate is the only existing switch.
- **Do not provide a MySQL service in the three standard jobs.** The tests are destructive by design: `reset_scratch_database()` (`mysql_test_support.py:115-154`) drops **every table** in the target database; guards restrict host to `localhost`/`127.0.0.1`/`::1`, forbid `unix_socket` and `codevanta_db`/`codevanta`, and require prefix `codevanta_enqueue_test_` or `codevanta_migration_test_` (`:25-34,67-102`). A single scratch DB named `codevanta_migration_test_*` satisfies both the enqueue and migration suites (M4 §5).
- **If added later:** a separate, non-matrix, **serial** job (`pytest` without `-n`) backed by a loopback MySQL 8.0 service container and job-isolated credentials is required; concurrent `DROP TABLE`/`alembic upgrade head` calls would race (M4 §5, §7). Because `run_alembic()` invokes `python -m alembic` with `cwd=Backend` and an explicit `DATABASE_URL` (`mysql_test_support.py:156-167`), `requirements-dev.txt` installation is sufficient. Whether this job becomes required is an owner decision (M4 §10.1); give it a distinct name (e.g. `backend-mysql`) if created.

---

## 8. Independence of the three required checks (determination 8)

**Yes — `backend`, `frontend`, and `lint` can run fully independently and in parallel.**

- No `needs:` edges: none of the three jobs consumes another's outputs, artifacts, or services; each runs on its own fresh runner.
- Distinct, self-contained installations: `backend` and `lint` each install `Backend/requirements-dev.txt`; `frontend` and `lint` each run `npm ci`. No shared cache, database, or working-tree mutation between jobs (all write only inside their ephemeral runner).
- Clean workspace assumption: checkout on `pull_request` uses a fresh workspace, so the 10 pre-existing untracked review artifacts in the developer workspace do not exist in CI; still avoid `git clean -fd` / `git add -A` in workflow steps (M2 §7.6).
- Artifact/caching decisions (`actions/cache` for pip/npm) are optional optimizations and, if added later, must not change job `name:` values or introduce matrices.

---

## 9. Avoiding duplicate or ambiguous check names (determination 9)

1. **One workflow file, one job per required category:** `.github/workflows/ci.yml` with `name: CI` and exactly three jobs named literally `backend`, `frontend`, `lint`.
2. **Explicit literal `name:` on every job** (no omitted `name:`, no `${{ }}` interpolation): GitHub otherwise uses `job_id`, which silently changes the required check string if a key is renamed.
3. **No `strategy.matrix`:** matrix expansion appends ` (value)` to check-run names (e.g. `backend (3.14)`), which would break exact required-check matching if the matrix changes. Pin Python 3.14 and Node 24 directly in the steps.
4. **No reusable `workflow_call` wrappers in the first gate:** check-run names come from the caller job, adding an indirection between the file and the protected name.
5. **Unique names repo-wide:** branch protection matches by check-run name, not workflow name; two jobs with the same `name:` in different workflows create ambiguity. Any future workflow (e.g. MySQL integration or deploy preview) must use distinct names such as `backend-mysql` or `deploy-preview`, and must not reuse `backend`, `frontend`, or `lint`.
6. **No workflow-name-based settings:** enter the job names (`backend`, `frontend`, `lint`), not `CI` or `CI / backend`, when configuring required status checks once available.
7. **Change-control rule:** renaming a job after branch protection is enabled leaves the old required check unmatched and blocks merges until protection is updated to the new name (or the first run with the new name exists). Decide the three strings once before enabling branch protection.

---

## 10. Alignment with GitHub Flow, one peer approval, and merge commits

| Workflow policy | How the 3 checks support it |
|---|---|
| GitHub Flow with **one peer approval** | The three checks plus 1 approving review on `main` (M8 §6 recommendation #1) form the PR gate. With 2 write collaborators (`priyankasaini3927` admin; `swagatikasamal0744-bit` write), the author cannot approve their own PR, so the other account supplies peer approval (M8 §5, corrected). `GITHUB_TOKEN` cannot approve reviews (`can_approve_pull_request_reviews: false`, M8 §3). |
| **Merge commits** (approved) | Use GitHub's merge-commit button (`allow_merge_commit: true` retained; disable `allow_squash_merge` and `allow_rebase_merge` per M8 §6). Merge commits preserve each microtask commit in `main` rather than collapsing the PR into one squashed commit. |
| **Preserve individual microtask commits** | One commit per microtask artifact (as done for M1–M8) plus a merge commit on PR merge keeps commit history granular; no rebase-and-merge or squash-merge that rewrites/discards individual commit boundaries. |
| Branch protection activation order | (1) Create `.github/workflows/ci.yml`; (2) open a PR and let `CI` run so `backend`, `frontend`, `lint` appear as check runs; (3) configure `main` protection/ruleset with those exact 3 checks + 1 approval + conversation resolution + no force-push/deletion (M8 §6); (4) enable merge-commit-only and `delete_branch_on_merge: true` if desired. Steps 1–4 are **not done** in this audit. |

---

## 11. Explicit verification status

| Item | Status | Basis |
|---|---|---|
| Absence of workflows / check runs | **Verified** | `git ls-files .github` empty, `Test-Path .github` false, M2 §3 (`git ls-tree`/`git log --all -- .github` empty) |
| Absence of branch protection / rulesets / required checks | **Verified** | `gh api .../branches/main/protection` → HTTP 404 "Branch not protected"; `gh api .../rulesets` → `[]` (M8; re-verified read-only) |
| Commands chosen per check | **Verified from sources; pass status unverified** | Exact manifests/scripts cited in §5; no install/test/build/lint executed |
| Runtimes 3.14 / 24 | **Evidence-based inference** | M3 §2/§3 (comment + `py314` invariant + local 3.14.6), M5 §3 (lockfile engines + local `v24.18.0`); Python 3.14 runner image availability unverified |
| Env var / secret requirements | **Verified statically** | `Backend/tests/conftest.py:17-22`, `Backend/app/core/config.py:28-44,72,144-155,344`, `src/services/api.js:5`; no secrets inspected |
| MySQL opt-in / destructive guards | **Verified statically** | `Backend/tests/mysql_test_support.py:21-34,49-56,115-167`, M4 §5/§6/§9 |
| Proposed check-run names `backend`, `frontend`, `lint` | **PROPOSED ONLY — NOT VERIFIED** | No workflow exists; no GitHub check runs emitted; branch protection cannot yet list them |
| `backend` / `frontend` / `lint` pass on Linux CI | **NOT executed / unverified** | No test, build, or lint command was run (M4 §11, M6 §11, M7 §10) |

---

## 12. Final audit verdict

**Verdict: the smallest source-backed required gate is exactly three independent checks — `backend` (Python 3.14, `Backend/requirements-dev.txt`, `python -m pytest` from `Backend/`), `frontend` (Node.js 24, `npm ci`, `npm run build` from repo root), and `lint` (backend `ruff check --no-cache .` + `bandit -r app -q -ll` from `Backend/`, frontend `npm run lint` from repo root) — proposed in one `.github/workflows/ci.yml` workflow named `CI`.** No environment variables, `.env` file, or repository secrets are required; `CODEVANTA_TEST_MYSQL_URL` stays unset so destructive MySQL scratch tests skip. The three job names are the exact strings to enter as required status checks **after** the first real workflow run creates them; none is verified today because no workflow or branch protection exists. Pairing these three checks with 1 peer approval and merge-commit-only merges preserves individual microtask commits under the approved GitHub Flow.

---

## 13. Final Git safety state (after audit)

- Branch: `main`; HEAD: `79c1aedff0caadb13c455c200c035df489bd4e6c`
- `git status --short --branch`:

```text
## main...origin/main
?? Backend/full-test-results.txt
?? docs/engineering/pr-workflow/day-1-m9-required-ci-checks-audit.md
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

Only `docs/engineering/pr-workflow/day-1-m9-required-ci-checks-audit.md` was created. All 10 pre-existing untracked review artifacts and M1–M8 reports are untouched; no workflow, application code, config, manifest, or lockfile was modified; no GitHub setting, branch, or PR was changed; nothing staged, committed, or pushed.
