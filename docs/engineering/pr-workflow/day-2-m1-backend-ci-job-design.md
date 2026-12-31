# Codevanta Day 2 — M1: Backend CI Job Design

**Document type:** Design-only specification (documentation; **no workflow implemented**)
**Repository:** `D:\Codevanta` (`priyankasaini3927/Codevanta`)
**Baseline:** branch `main`, HEAD `730db792a99ba357f87257ac25dce598da0f7080` (`730db79 docs(ci): define CI architecture and rollout`); local `main` in sync with `origin/main`; `Test-Path .github` = false, `git ls-files .github` = empty
**Status:** **[PROPOSED]** — `.github/workflows/ci.yml` does **not** exist, no check has run, and no GitHub setting has been changed

**Status labels used throughout:** **[APPROVED]** = explicitly approved by the repository owner; **[VERIFIED]** = directly verified in tracked source or read-only GitHub API inspection with exact citations; **[PROPOSED]** = design recommendation in this document, not yet applied; **[UNVERIFIED]** = cannot be established until a workflow runs or an external condition is checked. No test, build, lint, install, or workflow pass/fail status is claimed anywhere in this document.

---

## 1. Objective and scope

Produce a precise, implementation-ready specification for **one** GitHub Actions job — the `backend` job — inside the planned shared workflow `.github/workflows/ci.yml`, consistent with the approved Day 1 M10 CI architecture ADR. This is M1 of Day 2: **design only**.

**In scope:** job name, runner and Python runtime, checkout/setup requirements, dependency installation, dependency-cache decision, environment and secret contract, MySQL exclusion, pytest discovery/execution assumptions, failure diagnostics, independence from future `frontend`/`lint` jobs, unresolved risks, and the exact M1/M2 boundary.

**Out of scope:** creating `.github/` or any workflow YAML; selecting exact GitHub Action versions; creating or editing application code, dependencies, config, manifests, or lockfiles; implementing `frontend`/`lint` jobs; provisioning MySQL; changing GitHub settings, branches, or PRs; running tests, builds, lint, or installs; staging, committing, or pushing.

---

## 2. Relationship to the Day 1 M10 architecture ADR

Source of truth: `docs/engineering/pr-workflow/day-1-m10-ci-architecture-adr.md` (M10, committed at this baseline).

| M10 section | Relation to this M1 document |
|---|---|
| §3.1 (lines 71–79) | **[APPROVED]** three categories `backend`/`frontend`/`lint`; backend = Python 3.14 + `Backend/requirements-dev.txt` + tests from `Backend/`. M1 specializes only the backend category. |
| §4.1–§4.2 (lines 96–149) | M1 expands the shared workflow context (`.github/workflows/ci.yml`, `name: CI` as UI grouping, `on: pull_request: branches: [main]`, `ubuntu-latest`, no matrix/`needs:`, default read-only token) into step-level backend detail. Exact action versions remain deferred (M10 §4.2 line 149). |
| §5 (lines 153–167) | M1 keeps the naming model by reference: `backend` is a **[PROPOSED — unverified]** check-run name with explicit literal `name: backend`; workflow-level `name: CI` is UI grouping only; a check suite is a separate GitHub object whose name is not simply `CI`. |
| §6.1 (lines 173–182) | **Primary expansion target.** M10's 10-line backend specification row is expanded here into checkout/setup/install/test steps, cache decision, env/security contract, diagnostics, and compatibility rules. |
| §6.2–§6.3 (lines 184–208) | **Not duplicated.** `frontend` and `lint` job specifications stay in M10; M1 addresses them only for independence/name-collision rules (§12). |
| §7–§8 (lines 212–242) | Env/secret policy and MySQL exclusion are cited and specialized for `backend`, not restated as a full three-job policy table. |
| §9.2, §10.1–§10.2, §11 (lines 254–309) | Rollout order, validation criteria, and unresolved risks are cited to define the M1/M2 boundary (§14) without performing any implementation or GitHub change. |

**Anti-duplication rule:** M1 does **not** reproduce the three-job architecture, the frontend/lint command sets, the M1–M9 evidence matrices, or the GitHub Flow / branch-protection rollout. Supporting evidence is consolidated in M3 (backend dependencies/Python), M4 (backend test configuration), M7 (lint/formatting), M9 (required checks/names), and M10 (ADR).

---

## 3. Exact backend job specification [PROPOSED]

**Shared workflow context [PROPOSED; from M10 §4.1 lines 100–106]:** file `.github/workflows/ci.yml`; workflow-level `name: CI` (UI grouping/display label only — not a check-suite name and not a required status check); `on: pull_request` with `branches: [main]` (never `pull_request_target`); `ubuntu-latest`; no `strategy.matrix`, no `needs:`, no reusable workflows, no elevated `permissions:` block.

| Attribute | Exact proposed value | Evidence / status |
|---|---|---|
| Job key | `backend` | M9 §4 line 89; M10 §5 line 159 |
| Explicit job `name:` | `backend` (literal string; no omission, no `${{ }}` interpolation) | M10 §5 lines 159, 165; M9 §4 line 77, §9 line 213 |
| Check-run name | `backend` **[PROPOSED — unverified until a workflow runs]** | M9 §4 lines 77, 79, 136; M10 §5 line 167 |
| `runs-on` | `ubuntu-latest` | M10 §4.1 line 103, §6.1 line 177 (implicit in §4.2 line 118) |
| Python | **3.14** via `actions/setup-python` (`python-version: '3.14'`) | **[APPROVED]** M10 §3.1 line 74, §6.1 line 178; `Backend/requirements.txt:1`; `Backend/app/core/analysis_config.py:80,91-92` |
| Working directory | `Backend/` for install and test steps | **[VERIFIED]** M10 §6.1 line 179; M4 §9 line 186; `Backend/tests/conftest.py:11-13` |
| Step 1 | Checkout via `actions/checkout` (exact version chosen in implementation) | M10 §4.2 line 120, §4.2 line 149 |
| Step 2 | `actions/setup-python` with `python-version: '3.14'`, **no cache** (§7) | M10 §6.1 line 178, §10.1 step 1 line 273 |
| Step 3 — install | `python -m pip install -r requirements-dev.txt` with `working-directory: Backend` | M10 §6.1 line 180, §4.2 lines 121–122; M4 §9 line 187; M3 §7 lines 146–156 |
| Step 4 — test | `python -m pytest` with `working-directory: Backend` | M10 §6.1 line 181, §4.2 lines 123–124; M4 §9 lines 177–192; M9 §5 line 148 |
| `needs:` / matrix / `services:` / `container:` / `env:` / custom secrets | **None** | M10 §4.1 lines 104–106, §7 lines 214–221; M9 §8 lines 201–206 |

**Illustrative step shape (documentation only — `.github/workflows/ci.yml` NOT created):**

```yaml
jobs:
  backend:
    name: backend
    runs-on: ubuntu-latest
    steps:
      # actions/checkout (version decided at implementation)
      # actions/setup-python with python-version: '3.14' (no cache initially)
      - run: python -m pip install -r requirements-dev.txt
        working-directory: Backend
      - run: python -m pytest
        working-directory: Backend
```

The two exact commands are:

```powershell
python -m pip install -r requirements-dev.txt
python -m pytest
```

Both execute from `Backend/` (`working-directory: Backend` in GitHub Actions YAML).

---

## 4. Python 3.14 runtime decision and unresolved runner availability

**Decision [APPROVED runtime target; evidence-based inference]:** Python **3.14** (`python-version: '3.14'`), matching M10 §3.1 line 74, §6.1 line 178, and M9 §5 line 145.

**Repository evidence [VERIFIED]:**
- `Backend/requirements.txt:1` — `# Direct runtime dependencies (Python 3.14)` (comment only).
- `Backend/app/core/analysis_config.py:80,91-92` — `ruff_target_version: str = "py314"` with an enforced invariant (`raise ValueError("ruff_target_version must be py314")`), asserted in `Backend/tests/test_static_analysis_service.py:146-160` (M3 §2 lines 48–52).
- Local `.venv/pyvenv.cfg:1-5` — `version = 3.14.6`, `home = C:\Python314` (M3 §2 line 54); `cpython-314` bytecode tags (M3 §2 line 55).
- **No machine-enforced declaration:** `Backend/pyproject.toml:1-2` contains only `[tool.ruff.lint.flake8-bugbear] extend-immutable-calls = ["fastapi.Depends"]` — no `[project]`, `requires-python`, or pytest config; no `.python-version` or workflow pin exists (M3 §2 lines 57–64; `git ls-files` pattern verification).
- Dependency metadata only requires `>=3.11` at the strictest direct pin, while two PEP 695 parser tests skip below 3.12 (`Backend/tests/test_python_source_parser.py:220-221`, `Backend/tests/test_code_understanding_service.py:392`) and one `except*` test skips below 3.11 (`test_python_source_parser.py:979`; M3 §2 lines 52–64, §9 line 183). Python 3.15 is untested locally (M3 §5.3 line 124).

**Unresolved runner availability [UNVERIFIED]:** whether `ubuntu-latest` / the chosen `actions/setup-python` version supplies Python 3.14 is explicitly unverified and is implementation gate 1 in M10 §10.1 line 273 (also M10 §3.3 line 90, §11 line 296; M3 §8 line 174; M9 §4 line 136). **Cross-report contradiction noted without editing:** M4 §11 line 234 states "GitHub Actions Python 3.14 runner availability is independently verified and is not an open question", but M4 §1 line 35 describes only static test inspection and provides no supporting evidence. This M1 design retains the conservative M10/M3/M9 `[UNVERIFIED]` status and does not claim external verification.

---

## 5. Checkout and setup-python requirements

**[PROPOSED]:**
1. Check out the PR head/merge commit with `actions/checkout` on the `pull_request` event. Exact action version and any hardening flags (e.g. credential persistence) are implementation decisions for M2; **no value is invented here** (M10 §4.2 line 149).
2. Set up Python with `actions/setup-python` using the literal version `'3.14'` (§4), **without** `cache:` (§7). Confirm external runner availability before pinning the action version (M10 §10.1 step 1 line 273).
3. Keep the default read-only `GITHUB_TOKEN` (repository default `default_workflow_permissions: read`, `can_approve_pull_request_reviews: false`, M8 §3; M10 §4.1 line 106). Do **not** add an elevated `permissions:` block, a custom token, or `pull_request_target`.
4. Do **not** set `PYTHONPATH`: `Backend/tests/conftest.py:11-13` inserts `Backend/` into `sys.path`, and `Backend/tests/test_worker_architecture.py:176` explicitly pops `PYTHONPATH` in fresh-interpreter probes (M4 §7 line 155, §9 line 186).
5. Rely on `python -m pip` (§6) so installation targets the interpreter provisioned by `setup-python`, avoiding PATH ambiguity. `ruff` and `bandit` executables must remain on PATH because the analysis engine calls them by name (`Backend/app/core/analysis_config.py:77-78`, `Backend/app/core/config.py:58-59`; M3 §5.5 line 127; M7 §7 line 178).

---

## 6. Dependency installation command and working directory

**Exact installation command [PROPOSED], from `Backend/`:**

```powershell
python -m pip install -r requirements-dev.txt
```

**Evidence [VERIFIED]:**
- `Backend/requirements-dev.txt:1-5`: `-r requirements.txt` layers all 12 exact runtime pins from `Backend/requirements.txt:2-13` (`alembic==1.20.1`, `bandit==1.9.4`, `cryptography==51.0.1`, `fastapi==0.165.2`, `httpx==0.29.0`, `pydantic==2.14.4`, `pydantic-settings==2.16.4`, `PyMySQL==1.2.4`, `python-dotenv==1.2.4`, `ruff==0.17.7`, `SQLAlchemy==2.1.10`, `uvicorn==0.55.0`), plus `httpx2==2.18.1` and `pytest==9.2.0` (M3 §3–§4 lines 68–101; M10 §2.2 line 39).
- Pip resolves `-r requirements.txt` relative to `Backend/requirements-dev.txt`; running from `Backend/` also matches the test step's working directory (M3 §7 lines 146–156; M4 §9 line 186; M10 §6.1 lines 179–181).
- `Backend/pyproject.toml:1-2` has no `[build-system]` or `[project]`, so `pip install -e Backend` is **not** supported; file-based `-r` installation is required (M3 §5.4 line 125).
- Installing `requirements-dev.txt` puts `pytest`, `ruff`, and `bandit` on PATH; `ruff` and `bandit` are **runtime** dependencies spawned by the analysis engine, not merely dev linters (M3 §3 line 87, §6 lines 131–140; M7 §2 lines 45–55).
- M3 §7 line 149 notes the root-cwd equivalent `python -m pip install -r Backend/requirements-dev.txt`; this M1 design uses the `Backend/`-cwd form for consistency with `python -m pytest` and M10 §4.2 lines 121–124.

**Do not** add `pytest-xdist`, `-n auto`, `-W error`, a constraints file, hash checking, or a new dependency in M2: none is declared or configured today (M4 §6 line 137, §7 line 158, §9 line 191; M3 §5.1–§5.2 lines 122–123).

---

## 7. Dependency-cache (`no-cache`) decision and rationale

**Decision [PROPOSED]:** **do not enable dependency caching** in the initial `backend` job — omit `cache:` from `actions/setup-python` and do not add `actions/cache`.

**Evidence and rationale:**
1. **No reproducibility contract to key on:** only 14 exact direct pins exist; no `constraints.txt`, compiled Python lock, or hash manifest is tracked (`git ls-files` verification; M3 §4 line 101, §5.1–§5.2 lines 122–123, §8.2 line 172; M10 §11 line 298).
2. **A pip cache does not eliminate transitive drift:** `actions/setup-python`'s pip cache stores downloaded wheels/HTTP artifacts keyed on a hashed dependency file (`Backend/requirements-dev.txt`); pip still resolves transitive versions on each install. Caching therefore adds configuration surface without making installs deterministic or fixing the M3 §5.1 risk. (Platform behavior: **[VERIFIED platform understanding; not observed in this repo]**)
3. **Small, unmeasured benefit:** 14 direct pins plus transitive dependencies, with no prior CI run to measure install latency (M10 §11 line 297).
4. **Explicit deferral in the approved architecture:** M10 §9.2 step 7 line 264 lists caching under "Later (only after owner decision)"; M10 §4.2 line 149 leaves caching to the workflow-creation task; M9 §8 line 206 calls pip/npm caching an optional optimization that must not change job `name:` values or introduce matrices.

**Future option only [PROPOSED, not adopted]:** after first CI runs provide install-time evidence **and** the owner decides on transitive pinning, consider `actions/setup-python` built-in `cache: pip` with `cache-dependency-path: Backend/requirements-dev.txt` (exact action version chosen then). No matrix and no change to `name: backend`; pip's cache lives outside the checkout on the runner **[inference]**.

**Distinction:** this decision concerns *dependency installation* caching. It is unrelated to `ruff check --no-cache .` in the future `lint` job, which exists to avoid creating an unignored `.ruff_cache/` (M7 §4 line 126, §8 line 203; M10 §6.3 line 203).

---

## 8. Environment/security contract [PROPOSED policy; VERIFIED source basis]

**The proposed `backend` job requires no `env:` block at workflow, job, or step level.** No production `.env`, credentials, GitHub App secrets, or unnecessary variables are injected.

| Variable / secret | Backend job treatment | Source basis and safety rule |
|---|---|---|
| `CODEVANTA_TEST_MYSQL_URL` | **Must remain unset — never defined in `env:`** | `Backend/tests/mysql_test_support.py:21,51-56` skips opt-in MySQL tests when unset; setting it enables destructive `reset_scratch_database()` (`:115-154`); M10 §7 line 216, §8 lines 229–234 |
| `DATABASE_URL` | **Do not inject; never use as scratch-MySQL URL** | `Backend/tests/conftest.py:17-19` hard-sets a dummy localhost value before imports, overriding any CI value; repurposing it would bypass the dedicated guard validation in `mysql_test_support.py:25-34,67-102` and risk dropping all tables in a non-scratch database (M10 §7 line 217) |
| `APP_ENV`, `DEBUG`, `SQL_ECHO` | **Do not inject** | Hard-set by `Backend/tests/conftest.py:20-22` (M10 §7 line 218) |
| `TOKEN_ENCRYPTION_KEY`, `GITHUB_APP_*`, `GITHUB_CLIENT_*`, OAuth secrets | **Do not inject; no dummy values** | Defaults are `""` (`Backend/app/core/config.py:28-44`); a non-empty `TOKEN_ENCRYPTION_KEY` is validated as a Fernet key (`:144-155`); pytest fakes/mocks HTTP clients (M4 §9.4; M10 §7 line 220) |
| `Backend/.env`, `Backend/secrets/` | **Not read or required** | Gitignored (`.gitignore:26-31`); `.env` contents and `secrets/` contents were never read; `secrets/` is empty (M1 §5 line 155; M10 §7 line 223) |
| `VITE_API_BASE_URL` | Not applicable to `backend` | Frontend build-time public value only (`src/services/api.js:5`; M10 §7 line 219) |
| `GITHUB_TOKEN` | Automatic read-only token only | `default_workflow_permissions: read`, `can_approve_pull_request_reviews: false` (M8 §3); `pull_request`, never `pull_request_target`, keeps secrets away from PR code (M10 §4.1 line 102, §7 line 221) |

**Hygiene rules [PROPOSED]:** never introduce a workflow-level `env:` block containing `CODEVANTA_TEST_MYSQL_URL`, because it would propagate into future `frontend`/`lint` jobs and enable destructive tests; any future MySQL credential must be job-scoped and owner-authorized (M10 §8.2 lines 236–242). Avoid `git add -A` and `git clean -fd` in any CI recipe so the 10 pre-existing untracked review artifacts on developer workspaces are never swept into commits or deleted (M10 §7 line 223; M9 §8 line 205).

---

## 9. MySQL test exclusion and destructive-fixture rationale

**Policy [PROPOSED; VERIFIED source basis]:** exclude opt-in MySQL tests by leaving `CODEVANTA_TEST_MYSQL_URL` unset; do **not** add a MySQL service container or `services:` entry to `backend`.

**Why [VERIFIED]:**
- `Backend/tests/mysql_test_support.py:21,49-56`: `mysql_scratch_url()` calls `pytest.skip` when `CODEVANTA_TEST_MYSQL_URL` is unset, emitting `"CODEVANTA_TEST_MYSQL_URL is not set; real MySQL behaviour remains unverified by this run."` Guard behavior is still exercised locally via `monkeypatch.setenv` in `Backend/tests/test_mysql_test_support.py:156-192`, and error messages never embed URL credentials (`:6,57-62`; M4 §5 line 113, §6 line 133, §9 line 189).
- **Destructive by design:** `reset_scratch_database()` (`mysql_test_support.py:115-154`) runs `SET FOREIGN_KEY_CHECKS=0`, `SHOW TABLES`, and `DROP TABLE` for every table in the target database; invoked by `Backend/tests/test_analysis_run_enqueue_mysql.py:79,103` and `Backend/tests/test_job_lifecycle_migrations.py:346,557,605,655,698` (M10 §8.1 line 230).
- **Validation guards exist but are not a credential policy:** loopback hosts only (`localhost`, `127.0.0.1`, `::1`; `:34,72-80`), no `unix_socket` (`:67-70`), forbidden `codevanta_db`/`codevanta` (`:29,93-97`), required prefix `codevanta_enqueue_test_` or `codevanta_migration_test_` (`:25-28,98-102`), plus `test_job_lifecycle_migrations.py:325` restricting to `codevanta_migration_test_` (M4 §5 lines 110–119).
- **No marker-based exclusion:** 0 registered custom markers and no pytest config, so `-m "not mysql"` is **not** valid (M4 §6 line 135; M9 §7 line 193). Leaving the env var unset is the only supported opt-out.
- **No service or credential contract exists:** no Dockerfile, compose file, `.env.example`, or CI secret plan (M1 §6–§7; M2 §5 line 101; M10 §8.1 line 232). `xdist` is not declared and would race on the single shared scratch DB if MySQL were enabled (M4 §7 line 153, §9 line 191).

**Future isolated job prerequisites [PROPOSED, not authorized]:** distinct literal check-run name (e.g. `backend-mysql`), single-process pytest (no `-n`), no matrix, loopback MySQL 8.0 service, job-scoped scratch DB named `codevanta_migration_test_*`, job-scoped least-privilege `CODEVANTA_TEST_MYSQL_URL` secret (never `DATABASE_URL`), no credential logging, and explicit owner authorization including destructiveness and whether the job is required (M10 §8.2 lines 236–242; M9 §7 line 195).

---

## 10. Pytest discovery and execution assumptions

**Exact test command [PROPOSED], from `Backend/`:**

```powershell
python -m pytest
```

**[VERIFIED] discovery and bootstrap assumptions:**
- No pytest configuration exists (`pytest.ini`, `tox.ini`, `setup.cfg`, `[tool.pytest.ini_options]`; `Backend/pyproject.toml:1-2` is Ruff-only), so default discovery applies: `test_*.py` / `*_test.py`, recursive from `Backend/` (M4 §2 lines 43–50).
- **84** tracked `.py` files in `Backend/tests/` → **82** `test_*.py` modules, **1,392** `def test_` functions, **0** `class Test*`, **317** `@pytest.mark.parametrize`, **0** custom markers (M4 §2 lines 45–51, §6 lines 125–137; M10 §2.2 line 40).
- `Backend/tests/conftest.py:11-13` inserts `Backend/` on `sys.path`; `:17-22` sets `DATABASE_URL`, `APP_ENV`, `DEBUG`, `SQL_ECHO` **before** `:24-25` import `app.core.config` / `app.main`, protecting `Backend/app/core/config.py:72,344` (`settings = Settings()`) from needing `Backend/.env` or a live MySQL instance (M4 §3 lines 56–69).
- 41 SQLite modules create fresh per-test engines (43 in-memory creation sites: 38 function-scoped fixtures + 5 per-test inline/helper sites; plus 1 `tmp_path` file-backed SQLite test), with `finally: engine.dispose()` / `session.close()`; no module- or session-scoped SQLite engine exists (M4 §4 lines 85–102).
- `Backend/alembic.ini:8` uses `%(here)s/migrations` and `:89` leaves `sqlalchemy.url` blank; `Backend/tests/mysql_test_support.py:22,161` and `Backend/tests/test_worker_architecture.py:181` use `cwd=BACKEND_DIR` — all consistent with `Backend/` as working directory (M4 §9 line 186).
- No `-W error` (no `filterwarnings` policy), no `-n auto` (`pytest-xdist` undeclared and unsafe with MySQL), no `-m "not mysql"` (unregistered marker) (M4 §6 line 137, §7 line 158, §9 line 191; M9 §5 line 150).

---

## 11. Failure reporting and diagnostics [PROPOSED; VERIFIED source basis]

- **Default step log streaming is the sole reporting mechanism.** No custom reporter, JUnit XML, artifact upload, `--tb=short`, `-q`, `continue-on-error`, or `|| true` is configured or introduced (M4 §2 line 44, §6 line 137; M9 §5 line 150).
- `python -m pytest` prints full collection/test tracebacks and summary; a non-zero exit fails the step and therefore the `backend` check run, blocking merge once branch protection is configured (M10 §10.2 lines 283, 287). Install failure stops before pytest — no failure masking.
- **MySQL exclusion is visible, not silent:** `mysql_test_support.py:51-56` prints the skip reason quoted in §9, explicitly stating that real MySQL behavior remains unverified by the run.
- **Subprocess diagnostics:** `Backend/tests/test_worker_architecture.py:179-188` runs fresh-interpreter probes with `assert completed.returncode == 0, completed.stderr`, surfacing stderr on failure; `run_alembic()` (`mysql_test_support.py:156-173`) is only invoked by opt-in MySQL tests and is skipped in this job.
- **Secret hygiene of diagnostics:** no secrets are injected; guard errors omit URL credentials (`mysql_test_support.py:6,57-62`; `Backend/tests/test_mysql_test_support.py:181-192`).
- **No fabricated results:** current pass/fail status of `python -m pip install -r requirements-dev.txt` and `python -m pytest` is **[UNVERIFIED]** because neither command was executed (M10 §10.2 line 288, §11 line 297).

---

## 12. Independence from future frontend and lint jobs

**[PROPOSED]:**
- `backend` has **no `needs:`**, no `services:`, no shared cache, no artifacts, and no shared database with future `frontend` and `lint` jobs; all three start in parallel on separate fresh `ubuntu-latest` runners with independent checkouts and installs (M10 §4.1 lines 104–105, §10.2 line 284; M9 §8 lines 201–206).
- `lint` intentionally duplicates `python -m pip install -r requirements-dev.txt` (cwd `Backend/`) to keep exactly three approved checks; this duplication does not create a dependency between jobs (M10 §6.3 line 208; M9 §5 line 169).
- Explicit literal `name: backend`, no `strategy.matrix`, and no `workflow_call` wrapper keep the check-run name stable and free of suffixes (M10 §5 lines 164–167; M9 §9 lines 212–215).
- **Trigger compatibility:** `on: pull_request: branches: [main]` can later add `push` to `main` and/or `workflow_dispatch` without changing `backend`'s name (M10 §4.1 line 102).
- **Additional-job compatibility:** any later workflow/job (e.g. `backend-mysql` or a deploy preview) must use a distinct literal name and must not reuse `backend`, `frontend`, or `lint`; renaming `backend` after branch protection is enabled requires updating protection (M9 §9 lines 216–218; M10 §5 line 167).

---

## 13. Unresolved risks [VERIFIED risks / UNVERIFIED conditions]

| # | Risk / decision | Status | Evidence |
|---|---|---|---|
| 1 | Python 3.14 availability on `ubuntu-latest` / chosen `setup-python` version | **[UNVERIFIED]** | M10 §3.3 line 90, §10.1 step 1 line 273, §11 line 296; M3 §8 line 174; M9 §4 line 136; M4 §11 line 234 contradiction (§4) |
| 2 | Exact `actions/checkout` and `actions/setup-python` versions | **[UNVERIFIED]** | Deferred to implementation (M10 §4.2 line 149, §10.1 steps 1–2 lines 273–274) |
| 3 | First-run pass status of `pip install` and `pytest` on Linux Python 3.14; exact collected case count | **[UNVERIFIED]** | No install or test executed (M4 §2 line 51, §11 lines 229–234; M10 §11 line 297) |
| 4 | Transitive pip drift; no Python lock, constraints, or hashes | **[VERIFIED risk]** | M3 §5.1–§5.2 lines 122–123, §8 line 172; M10 §11 line 298 |
| 5 | `httpx2==2.18.1` unused dev pin installed by `requirements-dev.txt` | **[VERIFIED risk / unresolved intent]** | M3 §4 line 98, §5 line 118, §9 line 186; M10 §11 line 299 — do not silently remove |
| 6 | MySQL integration behavior unverified while exclusion is active | **[VERIFIED deliberate exclusion]** | M10 §8.1 line 234, §8.2 lines 236–242 |
| 7 | No CI secret-injection contract / `.env.example` (irrelevant to initial `backend` job, relevant to future MySQL job) | **[VERIFIED]** | M2 §5 line 101, §7 line 125 |
| 8 | 10 untracked review artifacts not gitignored | **[VERIFIED]** | M1 §7.5, M2 §7.6, M10 §7 line 223, §11 line 303; fresh CI workspace does not contain them, still avoid `git add -A`/`git clean -fd` |
| 9 | `.ruff_cache/` not explicitly in root `.gitignore` | **[VERIFIED]** | M1 §7.7, M7 §9, M10 §11 line 302 — belongs to future `lint` job (`ruff check --no-cache .`), not `backend` |

---

## 14. Explicit M1/M2 implementation boundary

**M1 (this document) [PROPOSED — design only]:** specifies the `backend` job contract above. It does **not** create `.github/` or `.github/workflows/ci.yml`, pick exact action versions, add caching or `env:` entries, add `frontend`/`lint`/MySQL jobs, change dependencies or application code, run any command, or touch GitHub settings/branches/PRs.

**Original Day 2 task allocation [PROPOSED — owner-specified]:** implementation is divided into focused microtasks; **M2 is not assigned the complete `backend` job** (runtime, dependency installation, and test execution belong to later microtasks):

| Microtask | Allocated scope |
|---|---|
| M2 | Workflow triggers |
| M3 | Python runtime |
| M4 | Dependency installation |
| M5 | Caching |
| M6 | Safe environment variables |
| M7 | Test execution |
| M8 | Failure reporting |

**Sequencing rule [PROPOSED]:** implementation sequencing must be planned so that each microtask produces **one meaningful, independently reviewable change**. Do not bundle future scopes forward merely to make an earlier microtask non-empty, and do not manufacture changes or commits to fit the sequence.

**Replanning flags [PROPOSED]:** **M5, M6, and M8 require replanning** if their approved decisions are simply to omit caching (§7), omit an `env:` block (§8), or retain default failure reporting (§11). Such no-op decisions do not by themselves produce a meaningful, independently reviewable change; reallocate or combine the scopes deliberately with owner approval rather than inventing changes or commits.

**Authorization rule [PROPOSED]:** no workflow implementation, `.github/` creation, command execution, or GitHub mutation happens without explicit owner authorization. **M9 and M10 implementation scope is not assigned yet.**

**Remaining M10 §10.1 / §9.2 rollout gates (unassigned to specific M numbers):** add `frontend` and `lint` jobs per M10 §6.2–§6.3 → open a PR and observe the first CI run to verify exact check-run names `backend`, `frontend`, `lint` (M10 §10.1 step 3, §10.2 line 283) → triage real command failures → configure `main` branch protection/ruleset with 3 required checks + 1 approving review + conversation resolution + no force-push/deletion → configure merge-commit-only merges → validate a merge commit preserving individual microtask commits. Deferred to separate owner decisions (M10 §9.2 step 7 line 264): MySQL job/credentials, caching, CODEOWNERS/teams, formatting/type checking, `httpx2` disposition, transitive lock/constraints, `VITE_API_BASE_URL`/deployment, and `.ruff_cache/` in `.gitignore`.

---

## 15. Explicit verification status and Git safety state

| Item | Status |
|---|---|
| Git baseline, `.github/` absence, 10 preserved untracked artifacts | **[VERIFIED]** read-only |
| Exact commands, cwds, env/secret policy, pytest discovery, MySQL guards | **[VERIFIED]** from tracked source with citations |
| Approved three-category architecture and backend runtime/install/test choice | **[APPROVED]** M10 §3.1 |
| Proposed `backend` job wiring, no-cache decision, diagnostics, compatibility rules | **[PROPOSED]** — not implemented |
| Python 3.14 runner availability; action versions; first-run pass status; check-run name `backend` | **[UNVERIFIED]** — no workflow has run |

**Git safety final state (after creating this document only):**
- Branch `main`; HEAD `730db792a99ba357f87257ac25dce598da0f7080`; `## main...origin/main`.
- Only `docs/engineering/pr-workflow/day-2-m1-backend-ci-job-design.md` is added (untracked, not staged or committed). All 10 pre-existing untracked review artifacts and the Day 1 M1–M10 reports remain untouched; no workflow, application code, config, manifest, or lockfile was modified; no GitHub setting, branch, or PR was changed; no install, test, build, or lint was run; nothing staged, committed, pushed, stashed, reset, checked out, or cleaned.
