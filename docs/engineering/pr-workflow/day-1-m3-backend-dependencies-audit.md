# Codevanta Day 1 — M3: Backend Dependencies and Python Version Audit

**Repository:** `D:\Codevanta`
**Audit type:** strictly read-only source inspection; only this single report is created
**Scope:** backend Python version declarations, dependency manifests, import/tooling usage, local virtual-environment context, and future CI installation compatibility

---

## 1. Audit scope and baseline

### Git safety baseline (before audit)

- Current branch: `main`
- HEAD commit: `353e49e23c08974200c082d204e3a5da99f1596a`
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

All 10 pre-existing untracked review artifacts and the M1/M2 reports are preserved.

### Methods

- Read `Backend/requirements.txt`, `Backend/requirements-dev.txt`, `Backend/pyproject.toml`, `Backend/alembic.ini`, `Backend/app/core/config.py`, `Backend/app/core/analysis_config.py`, `Backend/tests/conftest.py`, and `Backend/tests/mysql_test_support.py`.
- Searched tracked files for Python-version declarations (`requires-python`, `python_requires`, `sys.version_info`, `3.14`, `py314`, `.python-version`, `runtime.txt`, `Dockerfile`, workflows) and for imports/usage of each declared distribution.
- Inspected `.venv/pyvenv.cfg` and installed `.dist-info/METADATA` only for runtime version and dependency metadata (no environment files, secrets, package installs, tests, or builds).
- Distinguished **declared project requirements** from **local virtual-environment facts** and **inferences** throughout.

---

## 2. Python version declarations

**Verified facts:**

| Evidence | Path and line | Statement |
|---|---|---|
| Comment-only declaration | `D:\Codevanta\Backend\requirements.txt:1` | `# Direct runtime dependencies (Python 3.14)` |
| Analysis tool target | `D:\Codevanta\Backend\app\core\analysis_config.py:80` | `ruff_target_version: str = "py314"` |
| Enforced target invariant | `D:\Codevanta\Backend\app\core\analysis_config.py:91-92` | `if self.ruff_target_version != "py314": raise ValueError("ruff_target_version must be py314")` |
| Test asserting Ruff argv | `D:\Codevanta\Backend\tests\test_static_analysis_service.py:146-160` | Asserts `ruff check --isolated --no-cache ... --target-version py314 ...` |
| PEP 695 test guard | `D:\Codevanta\Backend\tests\test_python_source_parser.py:220-221`; `Backend/tests/test_code_understanding_service.py:392` | `@pytest.mark.skipif(sys.version_info < (3, 12), reason="PEP 695 requires Python 3.12+")` (tests parse source strings containing 3.12+/3.14 syntax; not runtime syntax in app code) |
| `except*` test guard | `D:\Codevanta\Backend\tests\test_python_source_parser.py:979` | `@pytest.mark.skipif(sys.version_info < (3, 11), reason="except* requires Python 3.11+")` |
| Local venv runtime | `D:\Codevanta\.venv\pyvenv.cfg:1-5` | `version = 3.14.6`, `home = C:\Python314`, `executable = C:\Python314\python.exe` |
| Compiled bytecode tags | `D:\Codevanta\Backend\app\__pycache__\analysis.cpython-314.pyc` (and siblings) | `cpython-314` cache tags consistent with local 3.14 interpreter |

**No machine-enforced Python version declaration exists:**

- `D:\Codevanta\Backend\pyproject.toml:1-2` contains only `[tool.ruff.lint.flake8-bugbear] extend-immutable-calls = ["fastapi.Depends"]` — no `[project]`, `requires-python`, `[build-system]`, or pytest configuration.
- No `.python-version`, `runtime.txt`, `setup.py`, `setup.cfg`, `tox.ini`, `noxfile.py`, `Dockerfile*`, `docker-compose*`, `.github/workflows/*`, or root `pyproject.toml` exists in tracked files (consistent with M1/M2).
- `D:\Codevanta\README.md:1` is `# Codevanta` only; `Backend/AUTHENTICATION.md` and `Backend/docs/architecture/` contain no Python version requirement.
- Installed metadata in local `.venv` shows the strictest `Requires-Python` floor among declared direct dependencies is `>=3.11` (`fastapi-0.165.2`, `sqlalchemy-2.1.10`, `uvicorn-0.55.0`, `pydantic_settings-2.16.4`, `starlette-1.10.0`, `httpx2-2.18.1`, `httpcore2-2.18.1`, `websockets-17.4`, `stevedore-5.10.0`, `pycparser-3.12`); e.g. `httpx-0.29.0` is `>=3.10`, `pytest-9.2.0` is `>=3.10`, `ruff-0.17.7` is `>=3.7`. No dependency metadata in the local venv requires 3.12+.

**Conclusion:** the declared/likely intended Python version is **3.14** (comment at `requirements.txt:1`, `py314` analysis target enforced in `analysis_config.py:80,91-92`, local venv 3.14.6), but this is **not enforced anywhere in project configuration**. Third-party pins would install on Python 3.11+, while full parser test coverage requires >=3.12 to avoid PEP 695 skips.

---

## 3. Runtime dependencies

Source: `D:\Codevanta\Backend\requirements.txt:1-13` (12 exact `==` pins; header calls them "Direct runtime dependencies (Python 3.14)").

| Package | Pin | Line | Usage evidence (source-grounded) |
|---|---|---|---|
| `alembic` | `1.20.1` | `:2` | `Backend/migrations/env.py:3` (`from alembic import context`); all 12 migration revisions import `alembic.op`; `Backend/tests/mysql_test_support.py:160` invokes `python -m alembic` |
| `bandit` | `1.9.4` | `:3` | Executed as external CLI by the analysis engine: `Backend/app/core/analysis_config.py:78` (`bandit_executable: str = "bandit"`), `Backend/app/core/config.py:59`, `Backend/tests/test_static_analysis_service.py:165` |
| `cryptography` | `51.0.1` | `:4` | `Backend/app/core/security.py:6` (`from cryptography.fernet import Fernet, InvalidToken`) |
| `fastapi` | `0.165.2` | `:5` | `Backend/app/main.py:1-3`, API routers under `Backend/app/api/v1/`, `Backend/app/api/dependencies.py` |
| `httpx` | `0.29.0` | `:6` | `Backend/app/services/github_api_client.py:8`, `github_app_service.py:13`, `github_user_service.py:8`, `auth_service.py:9`; also imported by API/service tests |
| `pydantic` | `2.14.4` | `:7` | `Backend/app/schemas/*.py`, `Backend/app/worker/contracts.py:25`, `Backend/app/core/config.py:9` |
| `pydantic-settings` | `2.16.4` | `:8` | `Backend/app/core/config.py:10` (`BaseSettings`, `SettingsConfigDict`); local metadata requires `pydantic>=2.7.0`, `python-dotenv>=1.2.2` |
| `PyMySQL` | `1.2.4` | `:9` | MySQL driver in `DATABASE_URL` (`mysql+pymysql://...` in `Backend/tests/conftest.py:18,38`); `Backend/tests/test_analysis_run_handler_persistence.py:16` imports `pymysql.err.IntegrityError` |
| `python-dotenv` | `1.2.4` | `:10` | No direct import in `Backend/app` or `Backend/tests`; transitively required by `pydantic-settings==2.16.4` (`Requires-Dist: python-dotenv>=1.2.2`), explicitly pinned here |
| `ruff` | `0.17.7` | `:11` | Executed as external CLI by the analysis engine: `Backend/app/core/analysis_config.py:77,79` (`ruff_executable: str = "ruff"`, `ruff_select = "E4,E7,E9,F,B,S"`), `Backend/app/core/config.py:58,60`, `Backend/tests/test_static_analysis_service.py:146-160` |
| `SQLAlchemy` | `2.1.10` | `:12` | ORM/engine across `Backend/app/models/`, `Backend/app/database/`, `Backend/app/services/`, `Backend/app/worker/` |
| `uvicorn` | `0.55.0` | `:13` | ASGI server; no Python import in `Backend/app`, but `Backend/app/core/logging.py:69` configures `logging.getLogger("uvicorn.access")`; used via CLI to serve `app.main:create_app` |

**Important nuance:** `ruff` and `bandit` are correctly placed in **runtime** requirements, not merely tooling — the analysis engine spawns them as subprocesses on analyzed source (`Backend/app/core/analysis_config.py:69-84`; `Backend/app/core/config.py:58-59`). `Backend/pyproject.toml:1-2` configures Ruff lint behavior for the project itself, so the same pin serves both linting and analysis execution.

---

## 4. Development dependencies

Source: `D:\Codevanta\Backend\requirements-dev.txt:1-5`.

| Entry | Pin | Line | Usage evidence |
|---|---|---|---|
| `-r requirements.txt` | (include) | `:1` | Layers all 12 runtime pins; pip resolves this relative to `Backend/requirements-dev.txt` |
| `httpx2` | `2.18.1` | `:4` | **No import or CLI usage anywhere in `Backend/app`, `Backend/tests`, `Backend/migrations`, or tracked docs** (only M1/M2/M3 audit reports mention it). Local `.venv` metadata: `httpx2` is Pydantic's "next generation HTTP client" (`httpx2-2.18.1.dist-info/METADATA:1-5`), `Requires-Python: >=3.11`, requires `httpcore2==2.18.1`, provides top-level `httpx2` package and `httpx2.exe` (`RECORD`), with `REQUESTED` marker |
| `pytest` | `9.2.0` | `:5` | `Backend/tests/conftest.py:6`, `Backend/tests/mysql_test_support.py:16`, and ~80 test modules |

No separate `requirements-lint.txt`, `constraints.txt`, hash manifest, `uv.lock`, `Pipfile.lock`, or `poetry.lock` exists (only `D:\Codevanta\package-lock.json` for the frontend).

---

## 5. Dependency consistency and risks

### Verified consistency

1. **No duplicate direct distribution pins:** the 12 names in `Backend/requirements.txt:2-13` are unique; `Backend/requirements-dev.txt:1` includes them once via `-r requirements.txt` and adds two distinct distributions (`httpx2`, `pytest`). Layering is correct in form.
2. **No direct version conflicts among pins:** local `.venv` contains all 14 declared packages at the exact pinned versions simultaneously (`alembic-1.20.1`, `bandit-1.9.4`, `cryptography-51.0.1`, `fastapi-0.165.2`, `httpx-0.29.0`, `pydantic-2.14.4`, `pydantic_settings-2.16.4`, `pymysql-1.2.4`, `python_dotenv-1.2.4`, `ruff-0.17.7`, `sqlalchemy-2.1.10`, `uvicorn-0.55.0`, `httpx2-2.18.1`, `pytest-9.2.0`), plus their transitive deps (`anyio-4.16.0`, `starlette-1.10.0`, `pydantic_core-2.50.5`, `httpcore-1.0.9`, `httpcore2-2.18.1`, `pyyaml-6.0.4`, `rich-15.0.0`, `click-8.5.1`, etc.).
3. **Pin-to-transitive consistency:** `httpx==0.29.0` requires `httpcore==1.*` (installed `1.0.9`); `httpx2==2.18.1` requires `httpcore2==2.18.1` (installed `2.18.1`); `pydantic-settings==2.16.4` requires `pydantic>=2.7.0` and `python-dotenv>=1.2.2` (installed `2.14.4`, `1.2.4`). Verified from `.venv\Lib\site-packages\*.dist-info\METADATA`.

### `httpx` / `httpx2` investigation (no assumption)

- `httpx==0.29.0` (`Backend/requirements.txt:6`) is **actively used** by the GitHub API/OAuth/auth services and tests (`Backend/app/services/github_api_client.py:8`, `github_app_service.py:13`, `github_user_service.py:8`, `auth_service.py:9`).
- `httpx2==2.18.1` (`Backend/requirements-dev.txt:4`) is **not imported or invoked anywhere in tracked source or tests**; repo-wide grep found only the declaration and M1/M2 audit commentary.
- `httpx2` is a **separate distribution** (Pydantic's `httpx2`, module `httpx2`, core dep `httpcore2==2.18.1`), not a newer version of `httpx`. Therefore it does **not** create a version conflict with `httpx==0.29.0`; both coexist in `.venv` with distinct `httpcore` / `httpcore2` stacks.
- **Verdict:** suspicious/unexplained unused dev dependency that duplicates the HTTP client stack; intent cannot be established from repository evidence. It must be treated as **requiring investigation**, not silently assumed intentional, conflicting, or safe to remove in M3.

### Reproducibility and installation risks

1. **Transitive dependencies unpinned / no lock:** exact `==` pins cover direct dependencies only. A fresh CI install can resolve newer transitive versions (`anyio`, `starlette`, `pydantic-core`, `certifi`, `idna`, `pluggy`, etc.) than the local `.venv` snapshot, breaking reproducibility without any change to `requirements*.txt`.
2. **No hash verification or constraints file:** supply-chain pinning is absent; `--require-hashes` cannot be used without adding hashes to all direct and transitive pins.
3. **Python interpreter not enforced:** no `requires-python` / `.python-version` / workflow pin. A CI runner on Python 3.11 would install every pinned dep (all `Requires-Python: >=3.11` or lower) yet skip `test_python_314_type_aliases_and_type_parameters_are_supported` (`Backend/tests/test_python_source_parser.py:220-221`) and `test_code_understanding_service.py:392`; 3.15 is untested locally.
4. **No installable Python package metadata:** `Backend/pyproject.toml:1-2` has no `[build-system]` or `[project]`, so `pip install Backend/` or `pip install -e Backend` is not a supported installation workflow; dependency installation must be file-based (`-r`).
5. **Environment coupling at import time:** `Backend/app/core/config.py:72` declares `DATABASE_URL: str` with no default and `:344` instantiates `settings = Settings()` reading `Backend/.env` (`:12-13,337-340`). `Backend/alembic.ini:89` leaves `sqlalchemy.url` blank (migrations read `settings.DATABASE_URL` in `Backend/migrations/env.py:19-49`). Pytest is protected because `Backend/tests/conftest.py:17-22` sets a safe `DATABASE_URL` before importing `app.*`; Alembic and worker invocations are not.
6. **CLI tools must be on PATH:** the analysis engine calls `ruff` and `bandit` by executable name (`Backend/app/core/analysis_config.py:77-78`, `Backend/app/core/config.py:58-59`), so installing `Backend/requirements.txt` (not just dev) is required for analysis execution, and CI must not obscure PATH for subprocesses.

---

## 6. Test/lint/security tooling

| Tool | Pin | Declared in | Role / evidence |
|---|---|---|---|
| `pytest` | `9.2.0` | `Backend/requirements-dev.txt:5` | Test runner; `Backend/tests/conftest.py:6`, ~80 `test_*.py` modules; `Backend/tests/mysql_test_support.py:16,21-34` gates opt-in MySQL tests via `CODEVANTA_TEST_MYSQL_URL` |
| `ruff` | `0.17.7` | `Backend/requirements.txt:11` | Project lint config at `Backend/pyproject.toml:1-2` (flake8-bugbear `fastapi.Depends` exemption); also analysis-engine subprocess (`Backend/app/core/analysis_config.py:77,79-80`, `--target-version py314` asserted in `Backend/tests/test_static_analysis_service.py:146-160`) |
| `bandit` | `1.9.4` | `Backend/requirements.txt:3` | Security scanner invoked as analysis-engine subprocess (`Backend/app/core/analysis_config.py:78`, `Backend/app/core/config.py:59`, `Backend/tests/test_static_analysis_service.py:165`) |
| `httpx2` | `2.18.1` | `Backend/requirements-dev.txt:4` | No test/lint/security usage found; unused dev pin (see §5) |

`Backend/tests/conftest.py:10-22` adds `Backend/` to `sys.path` and sets safe `DATABASE_URL`, `APP_ENV`, `DEBUG`, `SQL_ECHO` defaults before importing `app.*`, so `pytest` can be invoked from `Backend/` without `Backend/.env`. No `pytest.ini`, `[tool.pytest.ini_options]`, coverage tool, or frontend test runner exists (M1).

---

## 7. Backend CI recommendations (no workflow created)

**Recommended installation command** (run from repository root, or equivalently from `Backend/` with `-r requirements-dev.txt`):

```text
python -m pip install -r Backend/requirements-dev.txt
```

**Basis:**

- `Backend/requirements-dev.txt:1` includes `-r requirements.txt`, so one command installs all 12 runtime pins plus `pytest==9.2.0` (and the currently declared `httpx2==2.18.1`). Pip resolves the relative include against `Backend/requirements-dev.txt`, so cwd is not required to be `Backend/`.
- It installs `ruff==0.17.7` and `bandit==1.9.4` executables on PATH, needed both for lint/security checks and for the analysis-engine subprocess contract (`Backend/app/core/analysis_config.py:77-78`; `Backend/tests/test_static_analysis_service.py:146-166`).
- It matches the exact versions present in the working local `.venv` (§5), giving a reproducible baseline for direct dependencies today.

**Runtime and invocation recommendations for a future workflow:**

1. **Pin Python 3.14** explicitly in the future runner setup (e.g., setup-python `3.14`), grounded in `Backend/requirements.txt:1`, `py314` enforcement at `Backend/app/core/analysis_config.py:80,91-92`, and local `.venv` Python 3.14.6 (`.venv\pyvenv.cfg:1-5`). Treat 3.14 availability on the chosen CI runner as something to verify; do not claim untested 3.15 compatibility. Do not substitute 3.11/3.12/3.13 without accepting skipped PEP 695 parser tests.
2. **Run backend commands with working directory `Backend/`** (or `PYTHONPATH=Backend`), because app imports are top-level `app.*` (`Backend/app/worker/__main__.py:9-11`, `Backend/migrations/env.py:6-9`) and `Backend/tests/conftest.py:10-13` assumes `Backend/` on `sys.path`.
3. **Inject a safe `DATABASE_URL`** for non-pytest steps (Alembic/worker) because `Backend/app/core/config.py:72,344` requires it and `Backend/alembic.ini:89` is blank; pytest already sets a test default at `Backend/tests/conftest.py:17-22`. Never commit secrets or reuse `Backend/.env` values in CI.
4. **Keep MySQL opt-in/bounded:** `Backend/tests/mysql_test_support.py:21-34` requires `CODEVANTA_TEST_MYSQL_URL`, loopback host, and scratch database prefixes; only provision a MySQL service if the workflow intentionally satisfies those constraints.
5. **Follow-up before locking CI:** decide the disposition of `httpx2==2.18.1` and add a transitive lock/constraints (or hashes) plus a machine-readable `requires-python` / `.python-version` so CI is deterministic and version-enforced.

---

## 8. Open questions

1. **Python version policy:** should the project formally declare `requires-python` / `.python-version` as `>=3.14` (or exactly `3.14`), given that dependency metadata only requires 3.11+ and two tests skip below 3.12?
2. **`httpx2` intent:** why is `httpx2==2.18.1` in `Backend/requirements-dev.txt:4` when no tracked code imports it? Was it an experiment, a future migration to Pydantic's `httpx2`, or an accidental pin? Should it be removed or intentionally adopted?
3. **Transitive reproducibility:** should CI adopt a pinned `constraints.txt`, a compiled lock/hash file, or `pip-compile` output so transitive versions cannot drift?
4. **Packaging model:** will `Backend/pyproject.toml` gain `[project]`/`[build-system]` metadata for installable package workflows, or remain requirements-file-based?
5. **Python 3.14 runner availability:** which CI runner image/setup action version reliably provides Python 3.14 for the future workflow (requires external verification at workflow implementation time)?
6. **Tooling scope:** should Bandit/Ruff security checks in CI mirror `APPROVED_RUFF_SELECT = "E4,E7,E9,F,B,S"` (`Backend/app/core/analysis_config.py:9`) or use a separate lint policy?

---

## 9. Final findings

### Verified facts

- The only declared Python version is a **comment** in `Backend/requirements.txt:1` (`Python 3.14`), reinforced by `ruff_target_version = "py314"` enforced in `Backend/app/core/analysis_config.py:80,91-92` and asserted in `Backend/tests/test_static_analysis_service.py:146-160`. No `requires-python`, `.python-version`, workflow, or Docker file declares or enforces a Python version.
- `Backend/requirements.txt:2-13` has **12 exact-pinned direct dependencies**; `Backend/requirements-dev.txt:1-5` layers on runtime via `-r requirements.txt` and adds `httpx2==2.18.1` and `pytest==9.2.0`. There are no duplicate direct pins or version conflicts; all 14 declared pins coexist in the local `.venv`.
- `ruff` and `bandit` are runtime dependencies because the analysis engine executes them as subprocesses, not merely dev linters.
- `httpx==0.29.0` is actively used across GitHub/auth services; `httpx2==2.18.1` is an unused separate Pydantic HTTP client distribution (module `httpx2`, requires `httpcore2==2.18.1`) with zero imports or CLI usage in tracked code — **suspicious and requiring investigation, not proven intentional or conflicting**.
- Local `.venv` is Python 3.14.6 with all 14 declared pins installed at exact versions, but there is no Python lock/hash/constraints file for CI reproducibility.
- `Backend/app/core/config.py:72,344` requires `DATABASE_URL` at settings import; `Backend/tests/conftest.py:17-22` supplies a safe pytest default; `Backend/alembic.ini:89` is intentionally blank.

### Reasonable inferences

- **3.14 is the appropriate Python runtime to target for future backend CI** based on repository evidence (`requirements.txt:1`, `py314` analysis invariant, local 3.14.6 venv, `cpython-314` bytecode), while noting third-party pins only require 3.11+ and full parser tests require >=3.12. This is an inference from repository evidence, not an externally verified runner-compatibility claim.
- `python-dotenv==1.2.4` is explicitly pinned to satisfy/control the `pydantic-settings` transitive requirement.
- `httpx2` is most likely a leftover/experimental dev pin rather than a deliberate version conflict; its removal or adoption should be decided by the repository owner.

### Unresolved

- Authoritative reason for `httpx2==2.18.1`.
- Whether the project will enforce a formal Python version floor and pin transitive dependencies for CI.
- CI runner Python 3.14 availability and the eventual MySQL service strategy (deferred to subsequent microtasks).

---

## 10. Git safety final state (after audit)

- Current branch: `main`
- HEAD commit: `353e49e23c08974200c082d204e3a5da99f1596a`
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

Only `docs/engineering/pr-workflow/day-1-m3-backend-dependencies-audit.md` was added (with no other file changes). No packages were installed or removed, no tests/builds were run, no secrets were inspected, and no Git state-changing command was executed. The report is **not staged or committed**.
