# Codevanta Day 1 — M1: Repository Directory Structure Audit

**Repository:** `D:\Codevanta`
**Audit type:** strictly read-only inspection (no tests, builds, DB access, dependency installs, branch changes, staging, commits, or file deletions)
**Git safety baseline (before audit):**

- Current branch: `main`
- HEAD commit: `3585411dfe832e3b4bb83ce32659f418499af17f`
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

All 10 untracked review artifacts above were preserved untouched. The Git safety check is repeated at the end of this report.

---

## 1. Repository directory tree (generated directories excluded)

Tracked file count: **262** (`git ls-files`), distributed as `Backend/` 223, `src/` 30, `public/` 2, and 7 root files.

```text
Codevanta/
├── .gitignore                         # Root ignore rules (logs, node, Python, .env, secrets, caches)
├── README.md                          # Single-line "# Codevanta"
├── index.html                         # Vite entry HTML
├── package.json                       # Frontend manifest and npm scripts
├── package-lock.json                  # Frontend dependency lock
├── vite.config.js                     # Vite + React + Tailwind v4 config
├── eslint.config.js                   # ESLint flat config
├── public/
│   ├── favicon.svg
│   └── icons.svg
├── src/
│   ├── main.jsx
│   ├── App.jsx
│   ├── App.css
│   ├── index.css
│   ├── assets/                        # hero.png, react.svg, vite.svg
│   ├── components/                    # 7 JSX components
│   ├── data/                          # mockData.js
│   ├── pages/                         # 11 JSX pages
│   └── services/                      # api.js, authService.js, issueService.js, repositoryService.js
├── Backend/
│   ├── .env                           # Ignored local environment file (contents NOT inspected)
│   ├── alembic.ini                    # Alembic config (sqlalchemy.url left empty)
│   ├── AUTHENTICATION.md              # Browser auth / CSRF integration guide
│   ├── pyproject.toml                 # Ruff-only lint setting
│   ├── requirements.txt               # Pinned runtime dependencies
│   ├── requirements-dev.txt           # Pinned dev/test dependencies
│   ├── review_phase5.txt              # Tracked UTF-16LE review artifact (156,290 bytes)
│   ├── full-test-results.txt          # Untracked local test output
│   ├── app/                           # 105 Python files (application package)
│   │   ├── main.py                    # FastAPI create_app(), CSRF middleware, CORS, router mount
│   │   ├── api/                       # dependencies.py + v1/ (8 route modules)
│   │   ├── core/                      # config, exceptions, logging, security, lifecycle, limits
│   │   ├── database/                  # base, connection, session, check_connection, check_session
│   │   ├── models/                    # 17 SQLAlchemy ORM models
│   │   ├── schemas/                   # 10 Pydantic contract modules
│   │   ├── services/                  # 24 domain/integration services
│   │   └── worker/                    # 25 modules incl. __main__.py, runtime, handlers, leases
│   ├── migrations/                    # Alembic env.py, script.py.mako, README, versions/ (12 revisions)
│   ├── tests/                         # 84 files (82 test_*.py + conftest.py + mysql_test_support.py)
│   ├── docs/architecture/             # 13 engineering contract/ADR documents
│   ├── secrets/                       # Empty, ignored directory
│   ├── .pytest_cache/                 # Generated (ignored)
│   └── .ruff_cache/                   # Generated (self-ignored; see §8)
├── docs/engineering/pr-workflow/      # Created for this M1 report only
│   └── day-1-m1-repository-structure-audit.md
└── [untracked local review artifacts at root — see §8]
```

**Excluded generated/noisy directories** (present on disk, not part of the source tree): `.git/` (652 files), `.venv/` (5,184 files), `node_modules/` (16,813 files), `.pytest_cache/` (root and `Backend/`), `.ruff_cache/` (root and `Backend/`), and `Backend/app/**/__pycache__/` plus `Backend/migrations/**/__pycache__/` and `Backend/tests/__pycache__/`.

---

## 2. Backend structure summary

`Backend/` is a self-contained Python 3.14 FastAPI + SQLAlchemy + Alembic service. Imports use top-level `app.*`, so `Backend/` is the Python working root.

| Area | Path | Key contents |
|---|---|---|
| Application entry | `Backend/app/main.py` | `create_app()` sets `app.state.settings`, shared `GitHubApiClient`, cookie CSRF middleware, `register_exception_handlers`, CORS, `include_router(api_router, prefix=API_V1_PREFIX)` |
| API layer | `Backend/app/api/dependencies.py`, `Backend/app/api/v1/` | `get_current_user`; routers: `auth.py`, `analysis.py`, `installations.py`, `issues.py`, `webhooks.py`, `health.py`, `database.py`, `router.py` |
| Core | `Backend/app/core/` | `config.py` (`Settings`, env file `Backend/.env`, lines 12-13, 17-73, 337-340), `exceptions.py` (`AppException` + centralized handlers), `job_lifecycle.py`, `security.py`, `logging.py`, `repository_metadata.py`, `repository_snapshot_limits.py`, `python_source_parser.py`, `analysis_config.py` |
| Database | `Backend/app/database/` | `base.py`, `connection.py` (`create_configured_engine`), `session.py` (`get_db`), `check_connection.py`, `check_session.py` |
| Models | `Backend/app/models/` | 17 ORM models incl. `job.py`, `repository_snapshot.py`, `analysis_run.py`, `finding.py`, `github_installation.py`, `user.py`, `user_session.py`, `user_installation_access.py` |
| Schemas | `Backend/app/schemas/` | 10 strict Pydantic modules incl. `common.py` (`APIResponse`), `analysis.py`, `job.py`, `repository_code.py`, `auth.py` |
| Services | `Backend/app/services/` | 24 modules: GitHub API/OAuth/webhooks, analysis engine & persistence, `job_enqueue_service.py`, `analysis_run_enqueue_service.py`, `analysis_status_service.py`, `repository_snapshot_store.py`, `repository_access_service.py`, `repository_installation_service.py`, etc. |
| Worker | `Backend/app/worker/` | 25 modules; `python -m app.worker` entrypoint (`Backend/app/worker/__main__.py:1-24`), `bootstrap.py`, `registry.py`, `runtime.py`, `discovery.py`, `claim.py`/`claim_service.py`, `lease.py`, `completion_service.py`, `failure_service.py`, `recovery_service.py`, `heartbeat_service.py`, `timeout.py`, `shutdown.py`, `repo_snapshot_sync_handler.py`, `analysis_run_handler.py` |
| Migrations | `Backend/migrations/` | `env.py` reads `settings.DATABASE_URL` (lines 19-49), `alembic.ini` at `Backend/alembic.ini:8` (`script_location = %(here)s/migrations`, `sqlalchemy.url` empty at `:89`), `versions/` has **12** linear revisions with single head `c9d0e1f2a3b4_add_analysis_run_job_id.py` (verified by `Backend/tests/test_job_lifecycle_migrations.py:36-43,67-100`) |

---

## 3. Frontend structure summary

`src/` is a Vite 8 + React 19 + Tailwind CSS v4 single-page app; root `package.json` and `package-lock.json` own the frontend toolchain.

- **Entry/config:** `index.html`, `src/main.jsx`, `src/App.jsx`, `src/App.css`, `src/index.css`, `vite.config.js`, `eslint.config.js`.
- **Pages (11):** `src/pages/` — `Landing.jsx`, `Login.jsx`, `Signup.jsx`, `Dashboard.jsx`, `Repositories.jsx`, `Issues.jsx`, `AIReview.jsx`, `PullRequests.jsx`, `Reports.jsx`, `Settings.jsx`, `Placeholder.jsx`.
- **Components (7):** `src/components/` — `AppLayout.jsx`, `Navbar.jsx`, `Sidebar.jsx`, `StatCard.jsx`, `RepositoryCard.jsx`, `Charts.jsx`, `GlassTransition.jsx`.
- **Services (4):** `src/services/api.js` (Axios base URL `/api/v1`, `withCredentials: true`, CSRF header interceptor), `authService.js`, `repositoryService.js` (installations/repositories/catalog sync), `issueService.js` (empty file).
- **Data/assets:** `src/data/mockData.js`, `src/assets/` (`hero.png`, `react.svg`, `vite.svg`), `public/` (`favicon.svg`, `icons.svg`).
- **Scripts:** `package.json:6-11` — `dev`, `build`, `lint`, `preview`. No `test` script and no frontend test directory.

---

## 4. Test and documentation locations

### Tests (`Backend/tests/`, 84 files)

Tests are flat (no subdirectories) and grouped by feature prefix. Major clusters:

- **Worker (25 `test_worker_*.py`):** `test_worker_runtime.py`, `test_worker_claim*.py`, `test_worker_completion*.py`, `test_worker_failure*.py`, `test_worker_recovery*.py`, `test_worker_heartbeat*.py`, `test_worker_discovery*.py`, `test_worker_timeout*.py`, `test_worker_lease*.py`, `test_worker_contracts.py`, `test_worker_config.py`, `test_worker_logging.py`, `test_worker_main.py`, `test_worker_shutdown.py`, `test_worker_bootstrap.py`, `test_worker_registry.py`, `test_worker_architecture.py`.
- **Analysis (25 `test_analysis_*.py`):** API, enqueue, status, contracts, persistence, request schema, provider, static analysis, and handler sub-areas.
- **Repository / snapshot (12 `test_repo*`):** `test_repo_snapshot_sync_handler.py`, `test_repo_snapshot_sync_handler_contract.py`, `test_repo_snapshot_ref_resolver.py`, `test_repo_snapshot_ownership.py`, `test_repo_snapshot_installation_lifecycle.py`, `test_repo_snapshot_retrieval_split.py`, `test_repository_snapshot_store*.py`, `test_repository_snapshot_persistence.py`, `test_repository_code_service.py`, `test_repositories_api.py`.
- **Job lifecycle / enqueue (4 + migrations):** `test_job_enqueue.py`, `test_job_enqueue_mysql.py`, `test_job_lifecycle.py`, `test_job_lifecycle_migrations.py`.
- **Auth/API/support:** `test_analysis_api.py`, `test_api_dependencies.py`, `test_auth_service.py`, `test_security.py`, `test_installations_api.py`, `test_github_*.py`, `test_system_api.py`, `test_database_connection.py`, `test_logging.py`, `test_mysql_test_support.py`; shared helpers `conftest.py` and `mysql_test_support.py`.

`Backend/tests/conftest.py:10-22` inserts `Backend/` into `sys.path` and sets safe test `DATABASE_URL`/`APP_ENV` defaults before importing `app.*`. `Backend/tests/mysql_test_support.py:1-34` gates opt-in MySQL tests behind `CODEDVANTA_TEST_MYSQL_URL`, restricts to loopback hosts and scratch database prefixes (`codevanta_enqueue_test_`, `codevanta_migration_test_`), and forbids production DB names. There are **no frontend tests**.

### Documentation

- Root `README.md` is one line (`# Codevanta`) — no setup, test, architecture, or CI instructions.
- `Backend/AUTHENTICATION.md` — browser login/session cookies, `X-CSRF-Token`, `CORS_ORIGINS`, secure cookie deployment requirements.
- `Backend/docs/architecture/` — 13 engineering documents: ADR-008 lifecycle + schema compatibility audit; contracts for job enqueue, payload, lifecycle, model, discovery, claiming, migration; analysis-run handler contract; repo-snapshot-sync handler contract and milestone completion; worker implementation gap analysis.
- `Backend/review_phase5.txt` — tracked 156,290-byte UTF-16LE review artifact (BOM `FF FE`), distinct from documentation; exact provenance requires investigation.
- `docs/engineering/pr-workflow/` — created solely for this M1 report; no `docs/` existed before.

---

## 5. Important configuration and dependency files

| File | Facts |
|---|---|
| `D:\Codevanta\.gitignore` | Ignores `node_modules/`, `dist/`, `__pycache__/`, `*.py[cod]`, `.venv/`, `.env`, `.env.*` with `!.env.example`, `*.pem`, `secrets/`, `.pytest_cache/`, `.coverage`, editor/OS files. Does **not** explicitly ignore `.ruff_cache/`. |
| `D:\Codevanta\package.json`, `package-lock.json` | Frontend name `CodeVanta-frontend`; React 19, Vite 8, Tailwind 4, axios, react-router-dom, recharts, lucide-react, react-icons; ESLint 10 + React plugins. |
| `D:\Codevanta\vite.config.js`, `eslint.config.js` | React + Tailwind Vite plugins; ESLint flat config with `globalIgnores(['dist'])`. |
| `D:\Codevanta\Backend\requirements.txt` | 12 pinned dependencies, including Ruff and Bandit tooling. FastAPI 0.165.2, Uvicorn 0.55.0, SQLAlchemy 2.1.10, Alembic 1.20.1, PyMySQL 1.2.4, Pydantic 2.14.4, pydantic-settings 2.16.4, cryptography 51.0.1, httpx 0.29.0, python-dotenv 1.2.4, ruff 0.17.7, bandit 1.9.4 (header comments Python 3.14). |
| `D:\Codevanta\Backend\requirements-dev.txt` | `-r requirements.txt`, `httpx2==2.18.1`, `pytest==9.2.0`. |
| `D:\Codevanta\Backend\pyproject.toml` | Only `[tool.ruff.lint.flake8-bugbear] extend-immutable-calls = ["fastapi.Depends"]` — no `[project]` metadata, no pytest/ruff global settings. |
| `D:\Codevanta\Backend\alembic.ini`, `Backend/migrations/env.py` | `sqlalchemy.url` intentionally blank; migrations read `settings.DATABASE_URL`. |
| `D:\Codevanta\Backend\app\core\config.py` | `Settings(BaseSettings)` loads `Backend/.env` (`:12-13,337-340`), requires `DATABASE_URL`, defines GitHub App/OAuth, session/CSRF cookie, analysis engine, and worker settings with production safeguards. |
| `D:\Codevanta\Backend\.env`, `Backend/secrets/` | Present but ignored; `.env` contents and `secrets/` were **not read**; `secrets/` is empty. No `.env.example` or configuration template exists anywhere in the repository. |

No secrets, tokens, credentials, or `.env` contents were printed or inspected.

---

## 6. GitHub Actions and repository automation file locations

**None exist.** A recursive search for `.github/`, `.gitlab-ci.yml`, `azure-pipelines.yml`, `Jenkinsfile`, `Dockerfile*`, `docker-compose*`, `Makefile`, `.yml`/`.yaml`, and `.sh`/`.ps1`/`.bat` outside `.venv/` and `node_modules/` returned **zero matches**. There is no CI workflow, GitHub template, PR template, issue template, container definition, deployment manifest, or automation script in the repository. Identified automation-relevant locations are only the local tooling files `package.json:6-11`, `Backend/pyproject.toml`, `Backend/alembic.ini`, and `Backend/tests/conftest.py`. (Per scope, CI implementation details were not inspected.)

---

## 7. Potential structural issues relevant to future CI implementation

1. **No CI skeleton and no deployment/infrastructure files.** Any future PR workflow must introduce `.github/workflows/` from scratch, plus decide job layout for frontend and backend. There is no Dockerfile, compose file, or IaC to reuse.
2. **Monorepo-shaped root without a workspace manifest.** Frontend lives at the root (`package.json`, `src/`), Python backend in `Backend/` with its own requirements; no root `pyproject.toml`/`setup.py`/workspace config. CI will need explicit per-directory working directories and install commands (`npm ci` at root; pip install `-r Backend/requirements-dev.txt` for Python).
3. **Import-path and runtime-config coupling.** `Backend/tests/conftest.py:10-22` mutates `sys.path` and environment variables before importing `app.*`; `Backend/app/worker/__main__.py` and `Backend/migrations/env.py` expect `app.*` importable and `DATABASE_URL` supplied externally (`Backend/alembic.ini:89` is empty). CI steps must set cwd=`Backend` (or `PYTHONPATH=Backend`) and provide safe env vars.
4. **Test environment assumptions.** `Backend/tests/conftest.py:17-19` points default `DATABASE_URL` at a local MySQL test schema, and opt-in MySQL tests require a loopback MySQL server with scratch database prefixes via `CODEDVANTA_TEST_MYSQL_URL` (`Backend/tests/mysql_test_support.py:21-34`). CI must provide MySQL intentionally and never point destructive scratch tests at a shared database.
5. **10 untracked root + `Backend/` review artifacts are not ignored** (`full-test-results.txt`, `Backend/full-test-results.txt`, `m10-diff.txt`, `m5-source-review.txt`, `m9-api-diff.txt`, `m9-schema-diff.txt`, `p4-contract-review.txt`, `staged-review.patch`, `tmp-trace.txt`, `unstaged-review.patch`). CI recipes using `git add -A` or `git clean -fd` would either commit or delete user work; they must be excluded explicitly until the user disposes of them.
6. **Missing environment template.** `.gitignore:28-29` anticipates `!.env.example`, but no `.env.example` exists; `Backend/.env` is ignored and `Backend/secrets/` is an empty ignored directory. Future CI needs an explicit secret-injection plan and a safe template so `Settings` (`DATABASE_URL` required) can be configured without committing secrets.
7. **Ignore-rule and encoding hygiene.** `.ruff_cache/` is not in root `.gitignore`; it is currently self-ignored by its own `.ruff_cache/.gitignore` generated by Ruff. Also `Backend/review_phase5.txt` is UTF-16LE despite a `.txt` extension, which can confuse text diffs and linters.
8. **Documentation gap.** Root `README.md` has no setup/test/CI guidance, and no top-level `docs/` existed before this report; engineering contracts are concentrated in `Backend/docs/architecture/`.
9. **Frontend tooling gap.** No frontend test runner or test files; `package.json` lacks `engines` and `test` script; `src/services/issueService.js` is an empty file. Dev dependency `httpx2==2.18.1` alongside runtime `httpx==0.29.0` in `Backend/requirements-dev.txt:4` warrants verification before CI pins an environment.

---

## 8. Confirmed facts versus items requiring further investigation

### Confirmed by direct inspection

- Branch `main`, HEAD `3585411`, clean tracked tree, exactly 10 untracked review artifacts preserved (baseline).
- 262 tracked files; `Backend/` has 105 app Python files, 84 test files, 12 Alembic revisions, 13 architecture docs; `src/` has 30 files.
- No `.github/` directory, CI workflow, Docker/compose, Makefile, or deployment manifest.
- No `.env.example` template; `Backend/.env` exists and is ignored; `Backend/secrets/` is empty and ignored.
- Root `.gitignore` contents; `git check-ignore -v` confirms `.ruff_cache/` is self-ignored via `.ruff_cache/.gitignore:2:*`.
- `Backend/review_phase5.txt` starts with UTF-16LE BOM `FF FE` and is 156,290 bytes.
- Exact paths listed throughout §§1–7.

### Requiring further investigation (not performed in M1)

- Purpose and content of `Backend/review_phase5.txt` and the 10 untracked review artifacts (existence and preservation confirmed; content not consumed).
- Whether `httpx2==2.18.1` in `Backend/requirements-dev.txt` is intentional alongside `httpx==0.29.0`.
- Target Python/Node versions for CI (comment in `Backend/requirements.txt:1` says Python 3.14; `package.json` declares no `engines`).
- Intended secret provisioning and environment template design for CI/deployment.
- Whether `.ruff_cache/` should be added explicitly to root `.gitignore` and whether `Backend/review_phase5.txt` should be normalized or relocated.
- Deployment topology and any out-of-repo infrastructure/CI configuration.

---

## 9. Exact file paths supporting important findings

| Finding | Supporting path(s) |
|---|---|
| Git baseline and untracked artifacts | `D:\Codevanta\.git` (HEAD, index); `D:\Codevanta\Backend\full-test-results.txt`, `D:\Codevanta\full-test-results.txt`, `D:\Codevanta\m10-diff.txt`, `D:\Codevanta\m5-source-review.txt`, `D:\Codevanta\m9-api-diff.txt`, `D:\Codevanta\m9-schema-diff.txt`, `D:\Codevanta\p4-contract-review.txt`, `D:\Codevanta\staged-review.patch`, `D:\Codevanta\tmp-trace.txt`, `D:\Codevanta\unstaged-review.patch` |
| Root ignore rules / env & secret ignores | `D:\Codevanta\.gitignore:12,18,23,26-31,34` |
| Frontend entry and tooling | `D:\Codevanta\package.json:6-33`, `D:\Codevanta\package-lock.json`, `D:\Codevanta\vite.config.js`, `D:\Codevanta\eslint.config.js`, `D:\Codevanta\index.html`, `D:\Codevanta\src\main.jsx`, `D:\Codevanta\src\services\api.js` |
| Backend app entry and config | `D:\Codevanta\Backend\app\main.py`, `D:\Codevanta\Backend\app\core\config.py:12-13,17-73,337-340`, `D:\Codevanta\Backend\app\api\v1\router.py` |
| Worker entrypoint | `D:\Codevanta\Backend\app\worker\__main__.py:1-24`, `D:\Codevanta\Backend\app\worker\bootstrap.py` |
| Alembic configuration and linear head | `D:\Codevanta\Backend\alembic.ini:8,89`, `D:\Codevanta\Backend\migrations\env.py:19-49`, `D:\Codevanta\Backend\migrations\versions\c9d0e1f2a3b4_add_analysis_run_job_id.py`, `D:\Codevanta\Backend\tests\test_job_lifecycle_migrations.py:36-43,67-100` |
| Python dependencies and Ruff config | `D:\Codevanta\Backend\requirements.txt:1-13`, `D:\Codevanta\Backend\requirements-dev.txt:1-5`, `D:\Codevanta\Backend\pyproject.toml:1-2` |
| Test harness and MySQL safety | `D:\Codevanta\Backend\tests\conftest.py:10-22`, `D:\Codevanta\Backend\tests\mysql_test_support.py:1-34` |
| Engineering docs / auth guide | `D:\Codevanta\README.md:1`, `D:\Codevanta\Backend\AUTHENTICATION.md:1-47`, `D:\Codevanta\Backend\docs\architecture\` (13 `.md` files), `D:\Codevanta\Backend\review_phase5.txt` |
| Ignored local config and generated caches | `D:\Codevanta\Backend\.env` (not read), `D:\Codevanta\Backend\secrets\` (empty), `D:\Codevanta\.pytest_cache\`, `D:\Codevanta\.ruff_cache\.gitignore:2`, `D:\Codevanta\.venv\`, `D:\Codevanta\node_modules\` |

---

## 10. Git safety verification (after audit)

- Current branch: `main`
- HEAD commit: `3585411dfe832e3b4bb83ce32659f418499af17f`
- `git status --short --branch`:

```text
## main...origin/main
?? Backend/full-test-results.txt
?? docs/engineering/pr-workflow/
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

Only `docs/engineering/pr-workflow/day-1-m1-repository-structure-audit.md` was added (with its necessary parent directories). No pre-existing tracked or untracked file was modified or removed; no Git state-changing operation was run; the report is **not staged or committed**.
