# Codevanta Day 1 — M10: CI Architecture and Implementation ADR

**Document type:** Architecture Decision Record (documentation-only; no implementation)
**Repository:** `D:\Codevanta` (`priyankasaini3927/Codevanta`)
**Baseline for this ADR:** branch `main`, HEAD `7451a98226722efb0e1313fae5b9f0352301a11e` (`7451a98 docs(ci): identify required CI checks and names`)
**Status:** **Proposed / accepted in principle, not implemented** — no `.github/workflows/ci.yml` exists, no checks have run, and no GitHub settings have been changed

---

## 1. Purpose and status labels

This ADR consolidates the verified evidence of Day 1 audits M1–M9 into one concrete GitHub Actions CI architecture for the planned Codevanta GitHub Flow PR process. Every statement below is tagged with its epistemic status so that approved policy, verified source facts, proposals, and unverified items are never confused:

| Label | Meaning |
|---|---|
| **[APPROVED]** | Decision explicitly approved by the repository owner |
| **[VERIFIED]** | Fact directly verified in tracked source or read-only GitHub API inspection during M1–M9 (with exact citations) |
| **[PROPOSED]** | Architecture/implementation recommendation in this ADR; **not yet applied** |
| **[UNVERIFIED]** | Cannot be established until a workflow runs or an external condition is checked; no success or failure is claimed |

---

## 2. Consolidated verified evidence (M1–M9)

### 2.1 Repository layout and tooling [VERIFIED]

| Area | Verified fact | Source / report |
|---|---|---|
| Repo shape | Monorepo-shaped root without workspace manifest: frontend at repo root, Python backend in `Backend/`; `Backend/` uses top-level `app.*` imports | M1 §1–§3, §7.2; `Backend/app/worker/__main__.py:1-24`, `Backend/migrations/env.py:6-9` |
| CI state | **No `.github/` directory, no workflow YAML, no reusable workflow, composite action, Dependabot, CodeQL, Dockerfile, Makefile, or other CI config** in working tree, HEAD tree, or `.github/` git history; `.github/` not gitignored | M1 §6; M2 §3 (`git ls-tree`, `git log --all`, `git check-ignore`); re-verified at M10 baseline (`git ls-files .github` empty, `Test-Path .github` false) |
| Git baseline | `main` is default and only remote branch (`protected: false`); local `main` in sync with `origin/main`; 10 untracked review artifacts preserved | M1 §8, M2 §1, M8 §2–§3; M10 baseline `git status --short --branch` |
| Documentation | `README.md:1` is `# Codevanta` only; 13 architecture docs under `Backend/docs/architecture/`; no CI documentation existed in `README.md` or `Backend/docs/` at the time of M1/M2, while the Day 1 M1–M9 audit reports now exist in `docs/engineering/pr-workflow/` | M1 §4, M2 §6; M9 §12; this ADR |

### 2.2 Backend [VERIFIED]

| Area | Verified fact | Source / report |
|---|---|---|
| Python version | Comment `# Direct runtime dependencies (Python 3.14)` at `Backend/requirements.txt:1`; `ruff_target_version = "py314"` enforced at `Backend/app/core/analysis_config.py:80,91-92`; local `.venv` is Python 3.14.6; **no** `requires-python`, `.python-version`, or workflow pin | M3 §2, §9 |
| Dependencies | `Backend/requirements.txt:2-13`: 12 exact pins (incl. `ruff==0.17.7`, `bandit==1.9.4` as **runtime** deps spawned by the analysis engine); `Backend/requirements-dev.txt:1-5`: `-r requirements.txt`, `httpx2==2.18.1` (unused dev pin), `pytest==9.2.0` | M3 §3–§5, §9; `Backend/app/core/config.py:58-60`, `Backend/app/core/analysis_config.py:77-80` |
| Pytest | No pytest config; default `test_*.py` discovery; **84** tracked `.py` in `Backend/tests/` (**82** `test_*.py` modules, **1,392** `def test_`, **317** parametrize, 0 custom markers); 41 SQLite modules with per-test isolation; recommended CI command `python -m pytest` from `Backend/` | M4 §2, §4, §6, §9; `Backend/tests/conftest.py:10-25` |
| Env safety | `Backend/tests/conftest.py:11-13` inserts `Backend/` into `sys.path`; `:17-22` unconditionally sets `DATABASE_URL`, `APP_ENV`, `DEBUG`, `SQL_ECHO` **before** importing `app.*`; no `Backend/.env` needed for pytest; `Backend/app/core/config.py:72,344` requires `DATABASE_URL` and loads `Backend/.env`; `Backend/alembic.ini:89` leaves `sqlalchemy.url` blank | M3 §5.5, M4 §3, §9.3 |
| MySQL opt-in | `CODEVANTA_TEST_MYSQL_URL` (`Backend/tests/mysql_test_support.py:21`); `pytest.skip` when unset (`:51-56`); loopback-only hosts, no `unix_socket`, forbids `codevanta_db`/`codevanta`, requires prefix `codevanta_enqueue_test_` or `codevanta_migration_test_` (`:25-34,67-102`); `reset_scratch_database` drops all tables (`:115-154`); `run_alembic` uses `python -m alembic` in `Backend/` with explicit URL (`:156-167`); no `mysql` marker | M4 §5, §6, §9.4–§9.5 |
| Lint/security | `Backend/pyproject.toml:1-2` only `[tool.ruff.lint.flake8-bugbear] extend-immutable-calls = ["fastapi.Depends"]` (does **not** activate `B`); Ruff default selection `E4,E7,E9,F`; analysis engine uses `--isolated --select E4,E7,E9,F,B,S` on untrusted submitted code; M7-recommended project gates: `ruff check --no-cache .` and `bandit -r app -q -ll` from `Backend/` (105 files under `Backend/app/`); 46 `# noqa`, 0 `# nosec`, 223 inert `# type: ignore` | M7 §3, §4, §5, §8 |

### 2.3 Frontend [VERIFIED]

| Area | Verified fact | Source / report |
|---|---|---|
| Scripts | `package.json:6-11`: `dev` (`vite`), `build` (`vite build`), `lint` (`eslint .`), `preview` (`vite preview`); **no `test`, `typecheck`, or `format` script**; no `engines`/`volta`/`packageManager`; no `.nvmrc` | M5 §2–§3; M6 §3 |
| Node inference | Local `v24.18.0` / npm `11.16.0`; strictest locked `engines.node` constraint `^20.19.0 \|\| ^22.13.0 \|\| >=24`; **Node 24 is an evidence-based inference, not a project declaration** | M5 §3, §7 |
| Lock/install | `package-lock.json` lockfileVersion 3, 266 packages, exact root match (0 mismatches), `resolved`+`integrity` on 260 non-bundled packages; `npm ci` suitable | M5 §4 |
| Build | `vite.config.js:6-11` loads `@vitejs/plugin-react` + `@tailwindcss/vite`; default `dist/` output (`.gitignore:13`); all relative imports resolve with exact casing; Linux native bindings locked; only frontend env var `VITE_API_BASE_URL` (`src/services/api.js:5`, safe localhost fallback, build-time public value) | M6 §3–§8, §9, §11 |
| Lint | `eslint.config.js:1-21` flat config: `globalIgnores(['dist'])`, `files: ['**/*.{js,jsx}']`, `@eslint/js` recommended + React Hooks recommended + React Refresh Vite, `globals.browser`; **0 `eslint-disable`**; ESLint errors fail by default, warnings do not unless `--max-warnings 0` | M7 §3, §4, §5, §8 |
| Formatting/types | No formatter (Prettier/Black/Ruff format) or type checker (mypy/pyright) configured; `.ruff_cache/` not explicitly in root `.gitignore` | M1 §7.7, M7 §6, §9 |

### 2.4 GitHub settings [VERIFIED]

| Area | Verified fact | Source / report |
|---|---|---|
| Protection | `GET /branches/main/protection` → HTTP 404 "Branch not protected"; `GET /rulesets` → `[]`; `GET /rules/branches/main` → `[]`; required approvals, status checks, conversation resolution, force-push/deletion restrictions **verified not configured** | M8 §2, §3, §7 |
| Merge/branch options | `allow_squash_merge: true`, `allow_merge_commit: true`, `allow_rebase_merge: true`, `allow_auto_merge: false`, `allow_update_branch: false`, `delete_branch_on_merge: false` | M8 §2, §3 |
| CODEOWNERS/teams | CODEOWNERS absent at `.github/CODEOWNERS`, `CODEOWNERS`, `docs/CODEOWNERS` (all 404; 0 tracked); `GET /teams` → `[]`; UI-level automatic reviewer assignment **unavailable/unverified** | M8 §2, §4 |
| Collaborators | 2 write collaborators: `priyankasaini3927` (admin), `swagatikasamal0744-bit` (write `pull`/`push`/`triage`); personal-user owner; PR authors cannot approve their own PRs | M8 §3, §5 (corrected) |
| Actions permissions | `enabled: true`, `allowed_actions: all`, `sha_pinning_required: false`; `default_workflow_permissions: read`, `can_approve_pull_request_reviews: false` | M8 §3 |
| Required-check names | **No check runs exist**; `backend`, `frontend`, `lint` are **proposed**, not verified GitHub check-run names | M9 §4, §11 |

---

## 3. Decision classification (M10)

### 3.1 Already approved by the user [APPROVED]

1. **Three required CI categories:** `backend`, `frontend`, `lint`.
2. **Backend check:** Python 3.14, install `Backend/requirements-dev.txt`, run backend tests from `Backend/`.
3. **Frontend check:** Node.js 24, `npm ci`, `npm run build`.
4. **Lint check:** backend Ruff/Bandit + frontend ESLint based on the reviewed M7 recommendations.
5. **PR process:** GitHub Flow with **one peer approval**.
6. **Merge strategy:** **merge commits**, preserving individual microtask commits.
7. **M10 scope:** documentation-only ADR; no workflow, GitHub setting, branch, PR, install, build, test, lint, or Git state change.

### 3.2 Proposed in this ADR [PROPOSED] — requires implementation in a later task

- One workflow file `.github/workflows/ci.yml` with workflow-level `name: CI`.
- Exactly three independent jobs with explicit literal names `backend`, `frontend`, `lint`, run on `ubuntu-latest` with no matrix and no reusable workflows.
- Safe environment policy (§7) and initial exclusion of MySQL integration tests (§8).
- Branch protection and merge-method rollout order (§9).

### 3.3 Explicitly unverified [UNVERIFIED]

- All three check-run names until a workflow actually runs; Python 3.14 availability on the chosen runner image; pass/fail status of every command; MySQL integration-test behavior; UI-only reviewer suggestion settings; repository-owner choices listed in §11.

---

## 4. Proposed workflow architecture

### 4.1 File, trigger, and runner [PROPOSED]

| Attribute | Specification | Rationale / evidence |
|---|---|---|
| File | `.github/workflows/ci.yml` | Single canonical CI entry point; `.github/` does not exist yet (M2 §3) |
| Workflow-level `name:` | `CI` | **Identifies the workflow in the GitHub Actions UI (UI grouping/display label)** — see §5 for the check-suite distinction |
| Trigger | `on: pull_request` with `branches: [main]`; optionally `push` to `main` and `workflow_dispatch` later | PR gate is the primary requirement; use `pull_request`, **never `pull_request_target`**, so untrusted PR code never receives secrets (M8 §3 default read token) |
| Runner | `ubuntu-latest` for all three jobs | Linux native bindings for `@tailwindcss/oxide`, `rolldown`, `lightningcss` are locked in `package-lock.json` (M6 §4, §9) |
| Matrix / reusable workflows | **None** | Avoids matrix-suffixed check-run names (e.g. `backend (3.14)`) and caller-vs-called job-name indirection (M9 §4, §9) |
| Job dependencies | **None** (`needs:` omitted) | Three independent jobs can run in parallel (M9 §8) |
| Permissions | Default read-only `GITHUB_TOKEN` (repository default `default_workflow_permissions: read`, `can_approve_pull_request_reviews: false`, M8 §3) | No elevated `permissions:` block and no custom secrets required (§7) |

### 4.2 Illustrative workflow shape (documentation only; file NOT created)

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
      # checkout; actions/setup-python with python-version: '3.14'
      - run: python -m pip install -r requirements-dev.txt
        working-directory: Backend
      - run: python -m pytest
        working-directory: Backend

  frontend:
    name: frontend
    runs-on: ubuntu-latest
    steps:
      # checkout; actions/setup-node with node-version: '24'
      - run: npm ci
      - run: npm run build

  lint:
    name: lint
    runs-on: ubuntu-latest
    steps:
      # checkout; setup-python 3.14; setup-node 24
      - run: python -m pip install -r requirements-dev.txt
        working-directory: Backend
      - run: ruff check --no-cache .
        working-directory: Backend
      - run: bandit -r app -q -ll
        working-directory: Backend
      - run: npm ci
      - run: npm run lint
```

Exact action versions (e.g. `actions/checkout`, `actions/setup-python`, `actions/setup-node`) and any caching are implementation decisions for the workflow-creation task; they must not alter job `name:` values or introduce matrices (M9 §9).

---

## 5. Naming model: workflow UI grouping vs check suite vs check-run names

| Concept | Value | Where it applies | Status |
|---|---|---|---|
| Workflow-level `name:` | `CI` | GitHub Actions UI workflow grouping/display label | [PROPOSED] |
| Check suite | Separate GitHub object tied to a workflow run for a commit; **its name is not simply the workflow name** | Checks API / commit-level suite object; **do not equate with `CI`** | [VERIFIED platform distinction; no suite exists yet] |
| Check-run name 1 | `backend` | Exact string for required status checks | [PROPOSED — to verify after workflow runs] |
| Check-run name 2 | `frontend` | Exact string for required status checks | [PROPOSED — to verify after workflow runs] |
| Check-run name 3 | `lint` | Exact string for required status checks | [PROPOSED — to verify after workflow runs] |

Rules (M9 §4, §9, corrected):
- The PR UI may show a workflow-grouped label such as `CI / backend`, while the check-run name itself is `backend`. Enter **only the check-run names** (`backend`, `frontend`, `lint`) in branch protection's "Required status checks"; never `CI` or `CI / backend`.
- Each job carries an **explicit literal `name:`** (no omitted `name:`, no `${{ }}` interpolation) so renaming a job key cannot silently change the protected string.
- No `strategy.matrix`, no `workflow_call` wrappers, and no duplicate `name:` across any future workflow (e.g. a later `backend-mysql` job must be distinct).
- **None of these check-run names is verified today** because no workflow has run. They become selectable in branch protection only after at least one PR workflow run emits them (M9 §11). Renaming a job after protection is configured requires updating protection, otherwise merges block on the stale required name.

---

## 6. Exact job specifications

### 6.1 Job `backend` [APPROVED category / PROPOSED wiring]

| Attribute | Value | Evidence |
|---|---|---|
| Check-run name | `backend` [PROPOSED] | M9 §4 |
| Runtime | Python **3.14** (`setup-python`) | [APPROVED]; evidence in `Backend/requirements.txt:1`, `Backend/app/core/analysis_config.py:80,91-92`, M3 §2 |
| Working directory | `Backend/` | [VERIFIED] M4 §9.1; `Backend/tests/conftest.py:11-13`, `Backend/alembic.ini:8` |
| Install | `python -m pip install -r requirements-dev.txt` | [APPROVED] install target; `Backend/requirements-dev.txt:1-5` includes all 12 runtime pins + `pytest==9.2.0`, puts `ruff`/`bandit` on PATH (M3 §4, §7) |
| CI command | `python -m pytest` | [VERIFIED recommendation] M4 §9; no `pytest.ini`/`addopts`; do **not** add `-W error` or `-n auto` (M4 §7, §9.6) |
| Coverage | 82 `test_*.py` modules, 1,392 `def test_` functions, 317 parametrize; per-test SQLite isolation; opt-in MySQL tests skip when `CODEVANTA_TEST_MYSQL_URL` is unset (guard behavior still exercised via `monkeypatch`) | M4 §2, §4, §6, §9.4 |

### 6.2 Job `frontend` [APPROVED category / PROPOSED wiring]

| Attribute | Value | Evidence |
|---|---|---|
| Check-run name | `frontend` [PROPOSED] | M9 §4 |
| Runtime | Node.js **24** (`setup-node`; bundled npm handles lockfileVersion 3) | [APPROVED]; inference from local `v24.18.0` and locked `engines.node` (M5 §3, §7) |
| Working directory | Repository root (`D:\Codevanta` / `${{ github.workspace }}`) | [VERIFIED] M5 §6, M6 §9; `package.json`, `package-lock.json`, `vite.config.js`, `index.html`, `src/` at root |
| Install | `npm ci` | [APPROVED]; `package-lock.json` lockfileVersion 3, 266 packages, exact root match, integrity (M5 §4) |
| CI command | `npm run build` → `vite build` | [APPROVED]; `package.json:8`; default `dist/` output, `.gitignore:13` (M6 §3, §4, §8) |
| Coverage | Build-time validation only; **no frontend test framework or `test` script exists** (M5 §5) | M5 §2, §5 |

### 6.3 Job `lint` [APPROVED category / PROPOSED wiring]

| Attribute | Value | Evidence |
|---|---|---|
| Check-run name | `lint` [PROPOSED] | M9 §4 |
| Runtimes | Python **3.14** + Node.js **24** in one job | Required to run both M7 toolchains while keeping exactly three checks (M9 §5) |
| Working directories | `Backend/` for Ruff/Bandit steps; repo root for `npm ci` / `npm run lint` | M7 §7, §8 |
| Backend install | `python -m pip install -r requirements-dev.txt` (cwd `Backend/`) | M7 §8; installs `ruff==0.17.7` and `bandit==1.9.4` |
| Backend Ruff | `ruff check --no-cache .` (cwd `Backend/`) | M7 §3, §8; default selection `E4,E7,E9,F`; loads `Backend/pyproject.toml:1-2`; `--no-cache` avoids creating unignored `.ruff_cache/` (M1 §7.7) |
| Backend Bandit | `bandit -r app -q -ll` (cwd `Backend/`) | M7 §8; 105 `.py` files under `Backend/app/`; `-ll` = medium/high severity |
| Frontend install | `npm ci` (cwd root) | M7 §8; installs `eslint@10.16.0` + plugins |
| Frontend ESLint | `npm run lint` → `eslint .` (cwd root) | `package.json:9`; `eslint.config.js:1-21`; errors fail CI by default, warnings need `--max-warnings 0` (M7 §3, §8) |

**Tradeoff [PROPOSED]:** `lint` duplicates `pip` and `npm ci` installs from `backend` and `frontend` to match the owner-approved three-category gate. Alternative layouts (fold lint into the two runtime jobs → 2 checks, or split `lint-backend`/`lint-frontend` → 4 checks) would contradict the approved three-category decision unless explicitly re-approved; changing job names later requires updating branch protection (M9 §5, §9).

---

## 7. Safe environment and secret handling [PROPOSED policy; VERIFIED source basis]

| Variable | Initial CI treatment | Source basis and safety rule |
|---|---|---|
| `CODEVANTA_TEST_MYSQL_URL` | **Must remain unset** in all three initial jobs | `Backend/tests/mysql_test_support.py:21,51-56` skips opt-in MySQL tests when unset; setting it enables destructive `reset_scratch_database()` (`:115-154`) |
| `DATABASE_URL` | **Do not set** in CI; **never use `DATABASE_URL` as the MySQL scratch-test URL** | `Backend/tests/conftest.py:17-22` hard-sets a dummy localhost `mysql+pymysql://test_user:test_pass@localhost:3306/test_codevanta` before importing `app.*`, overriding any CI value (M4 §3, §9.3). Repurposing `DATABASE_URL` for scratch tests would bypass the dedicated `CODEVANTA_TEST_MYSQL_URL` validation guards (loopback-only, forbidden `codevanta_db`/`codevanta`, required `codevanta_enqueue_test_`/`codevanta_migration_test_` prefixes at `mysql_test_support.py:25-34,67-102`) and risk dropping all tables in a non-scratch database. Only `run_alembic()` (`:156-167`) passes an explicitly validated scratch URL to its subprocess. |
| `APP_ENV`, `DEBUG`, `SQL_ECHO` | **Not injected** | Also hard-set by `Backend/tests/conftest.py:20-22` |
| `VITE_API_BASE_URL` | **Unset initially** (optional public build-time config, not a secret) | `src/services/api.js:5` falls back to `http://localhost:8000/api/v1`; Vite embeds the value in client JS (M6 §7); setting it changes API/OAuth base URL (`src/services/authService.js:6`) |
| GitHub App / OAuth / `TOKEN_ENCRYPTION_KEY` secrets | **Do not inject** any application secrets into the three checks | All default to `""` (`Backend/app/core/config.py:28-44`); pytest mocks/fakes HTTP clients and external subprocesses (M4 §9.4); do not pass a dummy `TOKEN_ENCRYPTION_KEY` because `config.py:144-155` validates it as a Fernet key when set |
| `GITHUB_TOKEN` | Automatic read-only token; no custom token or secret | M8 §3: `default_workflow_permissions: read`, `can_approve_pull_request_reviews: false`; use `pull_request` (not `pull_request_target`) to keep secrets away from PR code |

**Additional hygiene [VERIFIED]:** `Backend/.env` and `Backend/secrets/` are gitignored and were never inspected (M1 §5, M2 §5); no `.env.example` exists. Avoid `git add -A` or `git clean -fd` in any CI recipe so the 10 pre-existing untracked review artifacts on developer workspaces are never swept into commits or deleted (M1 §7.5, M2 §7.6).

---

## 8. MySQL integration tests: initial exclusion and prerequisites [VERIFIED risks / PROPOSED policy]

### 8.1 Why excluded initially
1. **Destructive by design:** `reset_scratch_database()` (`Backend/tests/mysql_test_support.py:115-154`) executes `SET FOREIGN_KEY_CHECKS=0`, `SHOW TABLES`, and `DROP TABLE` for every table in the target database; `test_analysis_run_enqueue_mysql.py:79,103` and `test_job_lifecycle_migrations.py:346,557,605,655,698` invoke it repeatedly.
2. **No test marker for selection:** 0 registered custom markers and no `pytest.ini`/`[tool.pytest.ini_options]` (M4 §6), so `-m "not mysql"` is not viable; leaving `CODEVANTA_TEST_MYSQL_URL` unset is the only supported opt-out.
3. **No service or credential contract exists:** no Dockerfile, compose file, MySQL service declaration, `.env.example`, or CI secret plan (M1 §6–§7, M2 §5); Alembic migrations spawned by `run_alembic()` need a real loopback database.
4. **Parallelism hazard:** xdist (`pytest-xdist`) is not declared and is unsafe with MySQL enabled because all tests share the single `CODEVANTA_TEST_MYSQL_URL` database (M4 §7).
5. **Unverified behavior:** no MySQL integration test has been executed in these audits, so current pass status is [UNVERIFIED].

### 8.2 Isolation and authorization required before enabling [PROPOSED prerequisites]
1. **Dedicated, non-required (initially) job** with a distinct check-run name (e.g. `backend-mysql`), **single-process pytest** (no `-n`), no matrix, and no shared cache/DB with `backend`, `frontend`, or `lint`.
2. **Loopback MySQL 8.0 service container** on `localhost`/`127.0.0.1` with **no `unix_socket`**, satisfying `ALLOWED_TEST_HOSTS` and the `unix_socket` rejection (`mysql_test_support.py:34,67-70`).
3. **Job-isolated scratch database** named with prefix `codevanta_migration_test_` — a single such DB satisfies both `ALLOWED_DATABASE_PREFIXES` (`:25-28`) and the migration-suite restriction (`test_job_lifecycle_migrations.py:325`); never `codevanta_db` or `codevanta` (`:29,93-97`).
4. **Separate dedicated `CODEVANTA_TEST_MYSQL_URL` secret/variable scoped only to that job**, with least-privilege scratch credentials; **never** reuse `DATABASE_URL` or any production/shared credential (§7). Credentials must never be logged (guard errors already avoid embedding them, `mysql_test_support.py:6,57-62`).
5. **Explicit owner authorization** for the service, credentials, destructive `DROP TABLE` behavior, and whether the new job becomes a required status check (M4 §10.1).
6. **Optional hardening:** add a `@pytest.mark.mysql` marker registered in `Backend/pyproject.toml` to allow explicit `-m "not mysql"` partitioning (M4 §10.2).

---

## 9. GitHub Flow, PR gate, and branch protection rollout

### 9.1 Approved workflow policy [APPROVED]
- **GitHub Flow with one peer approval:** feature branch off `main` → PR to `main` → three required checks pass + **1 approving review from the other collaborator** + resolved conversations → **merge commit** into `main` → delete branch (optional).
- **Merge commits, preserving individual microtask commits:** retain `allow_merge_commit: true` and disable `allow_squash_merge` and `allow_rebase_merge` (M8 §6 corrected). Merge commits preserve each microtask commit in `main`; no squash or rebase merge that collapses or rewrites individual commits.
- **Conversation resolution:** all review threads resolved before merge (M8 §6).
- **Peer-approval basis [VERIFIED]:** 2 write collaborators (`priyankasaini3927` admin; `swagatikasamal0744-bit` write); GitHub PR authors cannot approve their own PRs, so the other account supplies peer approval (M8 §5 corrected); `GITHUB_TOKEN` cannot approve PR reviews (`can_approve_pull_request_reviews: false`, M8 §3).

### 9.2 Current GitHub state [VERIFIED] and rollout sequence [PROPOSED]
Current state (M8; re-verified read-only at M9): `main` has **no branch protection and no rulesets** (HTTP 404 / `[]`), so no required approvals, status checks, conversation resolution, or force-push/deletion restrictions exist; all three merge methods are allowed; `delete_branch_on_merge: false`, `allow_auto_merge: false`, `allow_update_branch: false`; no CODEOWNERS or teams.

Rollout order (each step is a separate future action, **none performed here**):
1. Create `.github/workflows/ci.yml` exactly as specified in §4–§6 (no new dependencies, no workflow changes to app code).
2. Open a PR from a feature branch (never push directly to `main`) and let `CI` run so the exact check-run names `backend`, `frontend`, `lint` are emitted and observable.
3. Confirm in the Checks API / PR UI and the required-status-checks picker that exactly three check runs appear with those literal names (M9 §4, §11).
4. Enable branch protection or a ruleset on `main`: **require 1 approving review**, **require conversation resolution**, **require the three exact check names**, **disallow force pushes and deletions**, and decide "Include administrators" and any bypass actors (M8 §6).
5. Disable `allow_squash_merge` and `allow_rebase_merge`, keep `allow_merge_commit: true`; optionally enable `delete_branch_on_merge`, `allow_auto_merge`, and `allow_update_branch` (M8 §6).
6. Merge PRs via the merge-commit button; keep `can_approve_pull_request_reviews: false`.
7. Later (only after owner decision): optional MySQL job (§8), CODEOWNERS, `.ruff_cache/` in `.gitignore`, formatting/type checking, caching.

---

## 10. Implementation order and validation criteria

### 10.1 Implementation order [PROPOSED — later microtasks]
| Step | Action | Gate before proceeding |
|---|---|---|
| 1 | Externally verify Python 3.14 availability on `ubuntu-latest` / chosen `setup-python` version (M3 §8 [UNVERIFIED]) | Confirmed 3.14 runner support |
| 2 | Create `.github/workflows/ci.yml` with `name: CI` and three jobs with explicit literal `name:` (`backend`, `frontend`, `lint`), no matrix/reusable workflows, no secrets, `pull_request` trigger | YAML syntax valid; workflow contains exactly 3 jobs |
| 3 | Open a test PR and observe the first CI run | Three check runs emitted with exact names `backend`, `frontend`, `lint` |
| 4 | Triage any pre-existing lint/test/build failures revealed by the first run (pass status is [UNVERIFIED] today) | All three checks green on the PR |
| 5 | Configure `main` branch protection/ruleset with 3 required checks + 1 approving review + conversation resolution + no force-push/deletion | Protection API/ruleset confirms every setting |
| 6 | Configure merge-commit-only merge methods | `allow_merge_commit: true`, `allow_squash_merge: false`, `allow_rebase_merge: false` verified via API |
| 7 | Merge via merge commit; confirm individual microtask commits retained | `main` history contains each PR commit plus merge commit |

### 10.2 Validation criteria [PROPOSED — none verified yet]
- **Workflow identity:** `CI` shown as the workflow in GitHub Actions UI; no claim that a check suite's name equals `CI` (§5).
- **Exact check-run names:** `backend`, `frontend`, `lint` appear as three distinct check runs; no matrix suffix, duplicate name, or workflow-name prefix; branch protection accepts those exact strings.
- **Independence:** all three jobs start without `needs:`, run in parallel, and use only their own fresh runner workspace.
- **Commands and directories:** `backend` uses Python 3.14 + `Backend/` cwd + `requirements-dev.txt` + `python -m pytest`; `frontend` uses Node 24 + root cwd + `npm ci` + `npm run build`; `lint` uses both runtimes + M7's exact three lint commands.
- **Safe environment:** `CODEVANTA_TEST_MYSQL_URL` unset; `DATABASE_URL` not injected and never used as scratch URL; no `.env` or application secrets in CI; `ruff check --no-cache .` leaves no `.ruff_cache/`; no `git add -A`/`git clean -fd`.
- **PR gate:** merge blocked until all three checks pass, 1 peer approval exists, and conversations are resolved; force-push and deletion of `main` blocked; merge-commit-only available; individual microtask commits preserved.
- **No fabricated results:** no test, build, or lint pass/fail claim is made in this ADR; all pass status must come from an actual future workflow run.

---

## 11. Unresolved risks and owner decisions

| Risk / decision | Status | Evidence |
|---|---|---|
| Python 3.14 runner availability and action versions | [UNVERIFIED] | M3 §8; no workflow exists |
| First-run pass status of `pytest`, `ruff check`, `bandit -ll`, `npm ci`, `npm run build`, `npm run lint` | [UNVERIFIED] | M4 §11, M6 §11, M7 §10; no command executed |
| Transitive pip drift; no constraints/lock/hashes for Python | [VERIFIED risk] | M3 §5.1–§5.2, §8 |
| `httpx2==2.18.1` unused dev pin | [VERIFIED risk / unresolved intent] | M3 §4, §5, §8.2 |
| Bandit `-ll` vs analysis-engine `--severity-level all --confidence-level all`; Ruff default `E4,E7,E9,F` vs `--select E4,E7,E9,F,B,S` | [VERIFIED policy ambiguity] | M7 §8, §9 |
| ESLint warnings pass by default unless `--max-warnings 0` | [VERIFIED] | M7 §3, §8 |
| `.ruff_cache/` not explicitly in root `.gitignore` | [VERIFIED] | M1 §7.7, M7 §9 |
| 10 untracked review artifacts not gitignored | [VERIFIED] | M1 §7.5, M2 §7.6; still present at M10 baseline |
| MySQL service/credentials and whether a later MySQL job is required | [UNVERIFIED / owner decision] | M4 §10.1, §8 above |
| "Include administrators" and bypass roles/actors in branch protection | [UNVERIFIED / owner decision] | M8 §5, §6 |
| `delete_branch_on_merge`, `allow_auto_merge`, `allow_update_branch`; CODEOWNERS and teams | [VERIFIED false / absent] | M8 §2, §4, §6 |
| UI-level automatic reviewer suggestion toggle and per-PR defaults | [UNAVAILABLE / UNVERIFIED — not inferred disabled] | M8 §4, §7 |
| Formatting enforcement and type checking (mypy/pyright) | [VERIFIED absent / owner decision] | M7 §6, §9 |
| Deployment, `VITE_API_BASE_URL` target, SPA host fallback | [VERIFIED absent / owner decision] | M6 §9, §10 |

---

## 12. Source-report references

| Report | Path | Used for |
|---|---|---|
| M1 | `docs/engineering/pr-workflow/day-1-m1-repository-structure-audit.md` | Repo layout, two check roots, `.gitignore`, untracked artifacts, no automation |
| M2 | `docs/engineering/pr-workflow/day-1-m2-github-actions-audit.md` | Verified absence of `.github/`, workflows, templates, secret-injection contract |
| M3 | `docs/engineering/pr-workflow/day-1-m3-backend-dependencies-audit.md` | Python 3.14 evidence, 12+2 pins, `ruff`/`bandit` runtime role, `DATABASE_URL` coupling |
| M4 | `docs/engineering/pr-workflow/day-1-m4-backend-test-configuration-audit.md` | 84 test files, conftest env safety, SQLite isolation, MySQL guards, `python -m pytest` |
| M5 | `docs/engineering/pr-workflow/day-1-m5-frontend-dependencies-audit.md` | Node 24 inference, `npm ci`, 266 locked packages, no frontend tests |
| M6 | `docs/engineering/pr-workflow/day-1-m6-frontend-build-configuration-audit.md` | Vite 8 build pipeline, `npm run build`, `VITE_API_BASE_URL`, Linux native bindings |
| M7 | `docs/engineering/pr-workflow/day-1-m7-lint-formatting-audit.md` | Exact Ruff/Bandit/ESLint commands, suppression counts, no formatting/type checking |
| M8 | `docs/engineering/pr-workflow/day-1-m8-github-branch-pr-settings-audit.md` | Protection/rulesets absent, collaborators, merge methods, Actions permissions, GitHub Flow alignment |
| M9 | `docs/engineering/pr-workflow/day-1-m9-required-ci-checks-audit.md` | Three required checks, workflow/job/check-run naming model, independence, MySQL/env treatment |

---

## 13. Explicit verification status and Git safety state

| Item | Status |
|---|---|
| Consolidated M1–M9 evidence and source citations | [VERIFIED] by read-only inspection |
| Approved decisions in §3.1 | [APPROVED] by repository owner |
| Workflow `.github/workflows/ci.yml`, jobs `backend`/`frontend`/`lint` | [PROPOSED] — **not created** |
| Check-run names and workflow UI grouping | [PROPOSED — unverified] (no workflow has run) |
| Check-suite distinction | [VERIFIED platform fact; no suite exists yet] (§5) |
| Commands, working directories, and environment policy | [VERIFIED] from source audits |
| Runtime targets (Python 3.14 / Node.js 24) | [APPROVED / evidence-based inference]; Python 3.14 availability on GitHub Actions remains [UNVERIFIED] (§3.3, §10.1 step 1, §11; M3 §8) |
| Actual execution of the proposed CI (`backend`, `frontend`, `lint`) | [UNVERIFIED] — no workflow, test, build, or lint run |
| Branch protection / merge settings rollout | [PROPOSED] — **not applied** (M8 verified absent) |

**Final Git safety state:**
- Branch `main`; HEAD `7451a98226722efb0e1313fae5b9f0352301a11e`; `git status --short --branch`:

```text
## main...origin/main
?? Backend/full-test-results.txt
?? docs/engineering/pr-workflow/day-1-m10-ci-architecture-adr.md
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

Only `docs/engineering/pr-workflow/day-1-m10-ci-architecture-adr.md` was created. All 10 pre-existing untracked review artifacts and M1–M9 reports are untouched; no workflow, application code, config, manifest, or lockfile was modified; no GitHub setting, branch, or PR was changed; no install, build, test, or lint was run; nothing staged, committed, pushed, stashed, reset, or cleaned.
