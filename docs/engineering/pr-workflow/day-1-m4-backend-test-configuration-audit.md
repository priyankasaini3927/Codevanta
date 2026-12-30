# Codevanta Day 1 — M4: Backend Test Configuration Audit

**Repository:** `D:\Codevanta`
**Audit type:** strictly read-only source inspection; only this single report is created
**Scope:** `Backend/tests/` pytest configuration, fixtures, SQLite/MySQL isolation, markers, concurrency, external-service dependencies, and CI suitability

---

## 1. Audit scope and baseline

### Git safety baseline (before audit)

- Current branch: `main`
- HEAD commit: `4a8aa0da0e684a82712071498ed4bcd87acf3f7f`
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

All 10 pre-existing untracked review artifacts and the M1/M2/M3 reports are preserved.

### Methods

Read `Backend/tests/conftest.py` and `Backend/tests/mysql_test_support.py` in full; inspected representative SQLite and MySQL fixtures; performed static text/regex counts over `Backend/tests/test_*.py` for discovery patterns, fixtures, scopes, markers, skips/xfails, concurrency primitives, subprocess calls, and environment mutations. **No tests, builds, dependency installs, or database operations were executed**; all counts are derived from tracked source files.

---

## 2. Exact pytest discovery behavior and test file count

**Verified facts:**

- No pytest configuration file exists: no `pytest.ini`, `tox.ini`, `setup.cfg`, `noxfile.py`, or `[tool.pytest.ini_options]` section. `D:\Codevanta\Backend\pyproject.toml:1-2` contains only `[tool.ruff.lint.flake8-bugbear]`.
- Therefore pytest's **default discovery** applies: `python_files = test_*.py *_test.py`, `python_classes = Test*`, `python_functions = test_*`, recursive collection from the invocation directory with no configured `testpaths`, `markers`, `addopts`, or `filterwarnings`.
- `git ls-files Backend/tests` = **84 tracked `.py` files**, flat in one directory (no test subdirectories, only `__pycache__/` generated locally):
  - **82** `test_*.py` modules (`*_test.py` = 0).
  - `Backend/tests/conftest.py` (hook/fixture registration for `Backend/tests/`).
  - `Backend/tests/mysql_test_support.py` (shared opt-in MySQL helpers, not collected as tests).
- No `test_*.py` or `conftest.py` exists outside `Backend/tests/`.
- Test functions: **1,392** top-level `def test_` declarations across the 82 modules; **0** `class Test*` classes (purely function-based).
- **317** `@pytest.mark.parametrize` decorators expand these into a larger collected case count (exact collected count not derived here because no pytest collection was run).
- `Backend/tests/conftest.py:6-8` imports `pytest`, `fastapi.testclient.TestClient`, and `sqlalchemy.orm.Session`.

---

## 3. How `DATABASE_URL` is initialized before application imports

**Verified facts (`D:\Codevanta\Backend\tests\conftest.py:1-25`):**

1. `:11-13` computes `BACKEND_DIR = Path(__file__).resolve().parents[1]` and inserts `str(BACKEND_DIR)` at `sys.path[0]` if absent, making top-level `app.*` imports work regardless of pytest invocation directory.
2. `:17-22` **unconditionally assigns** environment variables *before* importing application code:
   - `DATABASE_URL = "mysql+pymysql://test_user:test_pass@localhost:3306/test_codevanta"` (dummy local test URL, not a secret)
   - `APP_ENV = "development"`, `DEBUG = "false"`, `SQL_ECHO = "false"`
3. Only then `:24-25` import `from app.core.config import Settings` and `from app.main import create_app`.

**Why this ordering matters:** `Backend/app/core/config.py:72` declares `DATABASE_URL: str` with no default, `:337-341` configures `SettingsConfigDict(env_file=ENV_FILE_PATH, ...)` pointing at `Backend/.env` (`:12-13`), and `:344` instantiates `settings = Settings()` at import time. Setting `DATABASE_URL` at `conftest.py:17-19` before `:24` prevents collection failures when `Backend/.env` or a real MySQL server is absent.

**Implication:** pytest overrides any externally provided `DATABASE_URL` in the test process; the `test_settings` fixture (`conftest.py:28-39`) likewise hardcodes the same dummy MySQL URL (`:38`). Tests needing different settings construct `Settings(...)` explicitly (e.g. `Backend/tests/test_analysis_api.py:110-114` adds a generated `TOKEN_ENCRYPTION_KEY`).

---

## 4. Shared fixtures, fixture scopes, and SQLite isolation strategy

**Verified facts — shared fixtures (`Backend/tests/conftest.py:28-56`), all function-scoped by default:**

| Fixture | Lines | Behavior |
|---|---|---|
| `test_settings` | `:28-39` | Returns `Settings(...)` with explicit dummy `DATABASE_URL`, `APP_ENV="development"`, `CORS_ORIGINS=["http://localhost:5173"]` |
| `app` | `:42-46` | `create_app(test_settings)`, `yield application`, then `application.dependency_overrides.clear()` in teardown |
| `client` | `:49-51` | `TestClient(app, raise_server_exceptions=False)` |
| `mock_db` | `:54-56` | `MagicMock(spec=Session)` |

Test modules define **102** additional `@pytest.fixture` decorators. **Only one** fixture in the entire suite declares an explicit scope: `@pytest.fixture(scope="module")` at `Backend/tests/test_analysis_run_enqueue_mysql.py:59` (`mysql_engine`). All other 101 + 4 conftest fixtures are function-scoped.

**SQLite isolation strategy (verified facts):**

- **41 of 82** test modules create in-memory SQLite engines (`43` creation sites: `38` inside `@pytest.fixture` declarations, `5` inside test functions or per-test helper functions; `71` `StaticPool` mentions).
- **All 38 fixture-based engines are function-scoped by default** (0 explicit `scope=` on any SQLite fixture, consistent with §4 above) and yield with `finally: engine.dispose()` / `session.close()`, e.g. `test_analysis_api.py:65-107`, `test_analysis_job_enqueue_response_schema.py:70-99`, `test_analysis_persistence.py:56-90`, `test_analysis_run_enqueue_service.py:49-94`, `test_analysis_run_handler_impl.py:118-170`, `test_analysis_run_handler_orchestration.py:161-216`, `test_analysis_run_pipeline_integration.py:140-194`, `test_job_enqueue.py:48-71`, `test_worker_runtime.py:77-87`, `test_worker_timeout.py:187-197`.
- Canonical pattern (`Backend/tests/test_analysis_api.py:65-107`):
  - `create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)` — single shared in-memory connection across threads **within that one engine instance**.
  - `@event.listens_for(engine, "connect")` sets `dbapi_connection.isolation_level = None` and `@event.listens_for(engine, "begin")` emits explicit `BEGIN`, emulating MySQL DDL/transaction semantics (pysqlite implicit BEGIN otherwise breaks savepoints/DDL).
  - Only the required `Table` objects are created per fixture (`test_analysis_api.py:81-90` creates 7 tables).
  - `try: yield engine / session finally: engine.dispose()` (`:91-94`) and `session.close()` (`:104-107`).
- **5 non-fixture creation sites (exceptions to the fixture pattern, all per-test invocation — no shared engines):**
  - `test_analysis_persistence.py:516` inside `test_caller_rollback_discards_run_and_findings_together` (`:510-553`), `finally: engine.dispose()` at `:551`.
  - `test_analysis_run_handler_persistence.py:853` inside helper `_fk_enforced_session_factory()` (`:852-866`), called once by `test_foreign_key_integrity_failure_does_not_trigger_replay` at `:1150`; caller disposes via `factory.kw["bind"].dispose()` at `:1192`.
  - `test_database_connection.py:71` inside `test_non_mysql_engines_are_not_configured` (`:70-76`), `finally: engine.dispose()` at `:76`.
  - `test_job_lifecycle.py:534` inside helper `_make_engine()` (`:533-538`), called per-test at `:490`, `:696`, `:709`, and via `_make_session()` at `:542`; engines disposed at `:505`, `:705`, `:725` (session closed at `:530`).
  - `test_worker_lease_predicates.py:62` inside function-scoped fixture `isolated_jobs` (`:46-69`) using `sqlite+pysqlite:///:memory:`; `connection.close()` and `engine.dispose()` at `:68-69`.
- Minimal in-memory SQLite engines without `StaticPool` are used for single-threaded unit tests (`test_analysis_run_handler_failure.py:85`, `test_auth_service.py:37`, `test_repository_snapshot_persistence.py:81`, `test_repository_snapshot_store.py:28`, `test_analysis_persistence.py:516`, `test_database_connection.py:71`, `test_worker_lease_predicates.py:62`); `test_repo_snapshot_sync_handler.py:214` uses `sqlite+pysqlite:///:memory:` with `StaticPool`.
- **Additional file-backed SQLite case (isolated):** `test_installations_api.py:1115-1201` (`test_concurrent_owner_claims_create_exactly_one_owner`) creates `sqlite:///{tmp_path}/concurrent-claims.sqlite3` (`:1118-1123`) with function-scoped `tmp_path` and `poolclass=NullPool`, then `engine.dispose()` at `:1201`.
- **Conclusion (verified across all 41 modules):** universal per-test database isolation **is established** — every SQLite engine is created fresh per test invocation (function-scoped fixture or inline/helper called within a test) and torn down on test exit; no module-level or session-scoped SQLite engine, shared in-memory database, or cross-test SQLite database state exists. Exceptions to the "function-scoped fixture" creation pattern are the 5 per-test inline/helper sites listed above, but they do not break isolation.

---

## 5. MySQL opt-in mechanism, safety guards, and destructive behavior

**Verified facts (`D:\Codevanta\Backend\tests\mysql_test_support.py:1-173`):**

- Opt-in env var: `MYSQL_TEST_URL_ENV = "CODEVANTA_TEST_MYSQL_URL"` (`:21`).
- `mysql_scratch_url()` (`:49-103`):
  - If unset → `pytest.skip(...)` (`:51-56`); if not `mysql` backend → `pytest.skip(...)` (`:64-65`).
  - Validation failures raise `RuntimeError` **without embedding URL credentials** (`:6`, `:57-62`, `:67-102`); `test_mysql_test_support.py:181-192` asserts secret strings never appear in error messages.
  - Guards: rejects `unix_socket` (`:67-70`); host must be exactly `localhost`, `127.0.0.1`, or `::1` (`:34,72-80`); database name required and identifier-quoted via `quote_mysql_identifier` (`:37-46,82-91`); forbids `codevanta_db` and `codevanta` (`:29,93-97`); requires prefix `codevanta_enqueue_test_` or `codevanta_migration_test_` (`:25-28,98-102`).
- `reset_scratch_database(engine)` (`:115-154`): `SET FOREIGN_KEY_CHECKS=0`, `SHOW TABLES`, `DROP TABLE` for **every table** in the validated scratch DB, then restores `FOREIGN_KEY_CHECKS=1` (with rollback/invalidation safety at `:127-153`). **Destructive by design.**
- `create_scratch_engine(url, **kwargs)` (`:106-112`) lazily imports `app.database.connection.create_configured_engine` (shared UTC session listener).
- `run_alembic(url, *args)` (`:156-167`): `subprocess.run([sys.executable, "-m", "alembic", *args], cwd=BACKEND_DIR, env={..., "DATABASE_URL": url}, capture_output=True, text=True, timeout=180, check=False)`; `assert_alembic_ok` (`:170-173`) asserts return code 0.

**Where used:** 10 `test_*_mysql.py` modules, `test_mysql_test_support.py`, `test_database_connection.py:115,143`, and `test_job_lifecycle_migrations.py:325,346,557,605,655,698`. The module-scoped `mysql_engine` fixture at `test_analysis_run_enqueue_mysql.py:59-104` calls `reset_scratch_database` at setup (`:79`), runs `run_alembic(url, "upgrade", "head")` (`:80`), seeds FK parents (`:83-100`), yields, then calls `reset_scratch_database` again and disposes (`:102-104`); a function-scoped `mysql_factory` (`:107-114`) deletes child rows (`findings`, `analysis_runs`, `jobs`) before each test. MySQL tests also bound InnoDB lock waits (`SET SESSION innodb_lock_wait_timeout = 2` at `test_analysis_run_enqueue_mysql.py:69-76`; 15 `lock_wait_timeout` mentions across 2 modules) and install a `faulthandler.dump_traceback_later(15, exit=False)` watchdog (`test_analysis_run_enqueue_mysql.py:15,972`). `test_job_lifecycle_migrations.py:324-325` further restricts the scratch DB prefix to `codevanta_migration_test_` via `mysql_scratch_url(allowed_prefixes=(MIGRATION_DB_PREFIX,))`, so a single CI scratch DB named `codevanta_migration_test_*` satisfies both enqueue and migration suites.

---

## 6. Markers, skip/xfail counts and reasons

**Verified counts (static source inspection of all 84 tracked `.py` files in `Backend/tests/`):**

| Category | Count | Source |
|---|---|---|
| `@pytest.mark.parametrize` | **317** | Across `test_*.py`; no custom markers registered anywhere |
| `@pytest.mark.skipif` | **3** | `test_code_understanding_service.py:392` and `test_python_source_parser.py:220` (`sys.version_info < (3, 12)`, "PEP 695 requires Python 3.12+"); `test_python_source_parser.py:979` (`< (3, 11)`, "except* requires Python 3.11+") |
| `@pytest.mark.xfail` | **0** | — |
| `@pytest.mark.skip` | **0** | — |
| Runtime `pytest.skip(...)` | **2** | `mysql_test_support.py:53` (env var unset) and `:65` (non-MySQL URL) — invoked by opt-in MySQL tests |
| `pytest.xfail(...)` / `pytest.warns(...)` | **0 / 0** | — |
| Registered custom markers (`pytest.ini`/`pyproject.toml`) | **0** | No pytest config exists; notably **no `mysql` marker** to deselect MySQL tests via `-m` |

There are no `filterwarnings` settings and no warning-as-error configuration.

---

## 7. Parallel execution safety (pytest-xdist assessment)

**No `pytest-xdist` is installed or declared** in `Backend/requirements-dev.txt:1-5`, and it was not installed or run for this audit. The following is a source-based assessment.

**Factors favoring parallel safety for the default (SQLite-only) suite (inference):**
- In-memory SQLite engines with `StaticPool` are created inside function-scoped fixtures and disposed after each test (§4); no shared file-based SQLite DB.
- `conftest.py:11-22` env/path initialization and `app.core.config.settings = Settings()` (`config.py:344`) execute per worker process in xdist's process model; identical safe defaults in every worker.
- `monkeypatch`-based process-global patches (`httpx.Client.send`, `subprocess.Popen`, `monkeypatch.setenv` only in `test_mysql_test_support.py:162,185`) are function-scoped and automatically reverted.
- The only non-function-scoped fixture (`test_analysis_run_enqueue_mysql.py:59`, module scope) lives inside one module, which xdist's default module distribution keeps within a single worker.
- Signal-handler tests install and assert restoration of `SIGINT`/`SIGTERM` (`test_worker_runtime.py:725-775`); safe across xdist worker processes.

**Factors making xdist unsafe or flaky:**
1. **Shared destructive MySQL scratch DB (primary blocker):** every opt-in MySQL test uses the single `CODEVANTA_TEST_MYSQL_URL` database. `reset_scratch_database()` drops all tables in that DB (`mysql_test_support.py:115-154`) at setup/teardown of multiple modules (`test_analysis_run_enqueue_mysql.py:79,103`; `test_job_lifecycle_migrations.py:346,557,605,655,698`), and `run_alembic()` migrates that same DB (`mysql_test_support.py:156-167`). With ≥2 xdist workers, concurrent `DROP TABLE`/`upgrade head`/row deletions (`test_analysis_run_enqueue_mysql.py:107-114`) would race and corrupt results. Because **no `mysql` marker exists**, MySQL tests cannot be excluded with `-m "not mysql"` — only by leaving `CODEVANTA_TEST_MYSQL_URL` unset.
2. **Tight timing budgets under CPU contention:** 19 `threading.Thread`, 6 `threading.Barrier`, and 24 `ThreadPoolExecutor` references across 16 modules; `BARRIER_TIMEOUT_SECONDS = 10` and `innodb_lock_wait_timeout = 2` (`test_analysis_run_enqueue_mysql.py:55,74`); `faulthandler.dump_traceback_later(15, exit=False)` (`:972`); `time.sleep(0.01)` (`test_worker_timeout.py:872`); `run_alembic` timeout 180s (`mysql_test_support.py:165`). Multiple workers on one host increase flake risk for wall-clock-sensitive tests.
3. **Fresh-interpreter subprocess probes:** `test_worker_architecture.py:167-196` (`_probe`) runs `subprocess.run([sys.executable, "-c", script], cwd=_BACKEND_DIR, env=env, timeout=60)` (4 `_probe(` lines); process-local but adds CPU overhead, and copies `os.environ` minus `PYTHONPATH`/`PYTHONSTARTUP` (`:175-178`).
4. **External subprocess guard is process-local:** many tests monkeypatch `subprocess.Popen` to forbid GitHub/tool execution (e.g. `test_analysis_run_worker_integration.py:111`, `test_analysis_run_handler_orchestration.py:153`, `test_analysis_run_pipeline_integration.py:132`, `test_static_analysis_service.py:445,489`); safe under xdist process isolation.

**Verdict:** **Inference:** `-n auto` is likely safe for the default SQLite-only suite but **unsafe when `CODEVANTA_TEST_MYSQL_URL` is set** unless each worker receives a distinct scratch database (unsupported by the current single-URL helper) or MySQL tests are kept in a separate serial job. Treat xdist as an untested optimization, not a verified CI capability.

---

## 8. Test ordering assumptions and global state risks

**Verified facts / source-grounded risks:**

- **Import-time environment capture:** `conftest.py:17-25` hard-sets four env vars before `app.core.config` / `app.main` import; `app/core/config.py:344` creates module-global `settings`. Tests cannot change `DATABASE_URL` via environment for the default suite; they must pass explicit `Settings(...)` objects (as `test_settings` does). No cross-module ordering dependency was observed, but this is a global state coupling point.
- **Fixture override cleanup:** `conftest.py:42-46` clears `application.dependency_overrides` after each `app` fixture test, limiting leakage. Other modules construct their own `create_app(...)` and `dependency_overrides.update(...)` (e.g. `test_analysis_api.py:118+`).
- **Module-scoped MySQL parent rows:** `test_analysis_run_enqueue_mysql.py:59-114` creates parent `github_installations`/`repositories` rows once per module and assumes function-level `mysql_factory` deletes only child tables (`:107-114`), so tests in that module depend on parent rows persisting for the module's lifetime.
- **Process-global signals:** `test_worker_runtime.py:725-775` asserts `SIGINT`/`SIGTERM` handlers are installed during `run_worker` and restored afterward (`:758-759,774-775`); safe serially, hazardous if worker runtime tests ever run threaded inside one process.
- **No audit-hook leakage:** `sys.addaudithook` at `test_worker_architecture.py:141` is inside a string template executed in a fresh subprocess (`:167-187`), not in the pytest process.
- **Global `logging.` state:** 55 `logging.` mentions across 45 test modules (mostly logger configuration assertions, e.g. `test_logging.py:50,118`, `test_worker_logging.py:48`). No custom `filterwarnings` or warning policies.

---

## 9. Recommended CI test command, working directory, and environment requirements

**Recommended command (default safe CI gate):**

```text
# working directory: D:\Codevanta\Backend
python -m pytest
```

**Basis and environment requirements (verified facts where cited):**

1. **Working directory `Backend/`:** `Backend/tests/conftest.py:11-13` ensures `Backend/` on `sys.path`, `Backend/alembic.ini:8` sets `script_location = %(here)s/migrations`, `Backend/tests/mysql_test_support.py:22,161` and `Backend/tests/test_worker_architecture.py:181` use `cwd=BACKEND_DIR` / `Backend/`, and all 82 test modules live in `Backend/tests/`. Running from `Backend/` gives clean default discovery of `tests/` and matches `python -m pip install -r requirements-dev.txt` from M3.
2. **Python 3.14** (per M3 evidence: `Backend/requirements.txt:1`, `py314` target in `Backend/app/core/analysis_config.py:80,91-92`, local `.venv` 3.14.6) with `python -m pip install -r requirements-dev.txt` (installs pytest, ruff, bandit executables).
3. **No `DATABASE_URL` needed:** `Backend/tests/conftest.py:17-19` sets a safe dummy value before imports; do not attempt to override it via CI env (it is overwritten). No `Backend/.env` needed.
4. **Leave `CODEVANTA_TEST_MYSQL_URL` unset** for the default CI job: `mysql_test_support.py:51-56` skips opt-in MySQL tests, while `test_mysql_test_support.py` still validates guard behavior using `monkeypatch.setenv` (`:162,185`). No GitHub credentials or network access are required for the default suite (HTTP clients are monkeypatched/faked across tests).
5. **Optional separate serial MySQL job:** provide a loopback MySQL 8.0 service, a dedicated scratch database named `codevanta_migration_test_*` (satisfies `ALLOWED_DATABASE_PREFIXES` at `mysql_test_support.py:25-28` and the migration-suite restriction at `test_job_lifecycle_migrations.py:325`), no `unix_socket` (`:67-70`), and run single-process (`pytest` without `-n`) so `reset_scratch_database` cannot race.
6. **Do not add `-W error` or `-n auto` by default:** no warning policy is configured, and xdist is unverified/unsafe with MySQL enabled (§7).

---

## 10. Known CI risks and unresolved decisions

**Known CI risks:**

- Opt-in MySQL tests are destructive against the single `CODEVANTA_TEST_MYSQL_URL` scratch database; misconfigured CI env pointing at a shared DB is blocked only by host/name validation (`mysql_test_support.py:34,67-102`), so credentials must still be isolated per job.
- No `mysql` marker exists to split serial MySQL tests from parallel SQLite tests cleanly.
- `pytest-xdist` is not declared in `Backend/requirements-dev.txt` and is unsafe with MySQL enabled.
- No pytest configuration (`pytest.ini`/`[tool.pytest.ini_options]`) means no registered markers, no `testpaths`, no `addopts`, no `filterwarnings`, and no `xfail_strict`; future CI CLI flags must carry all such policy.
- Subprocess architecture probes (`test_worker_architecture.py:179`) and `run_alembic` (`mysql_test_support.py:159`) depend on `sys.executable` and `Backend/` cwd being valid in the CI image; missing `alembic` on PATH is avoided because Alembic is invoked as `python -m alembic`, but installed packages are still required.
- Local `.pytest_cache/`, `Backend/.pytest_cache/`, and `__pycache__/` are generated by test runs; `.ruff_cache/` is not explicitly ignored in root `.gitignore` (M1).

**Unresolved decisions:**

1. Should CI run only the default SQLite suite first, or also add a dedicated loopback MySQL job (and with which service/credentials)?
2. Should a `@pytest.mark.mysql` marker be introduced (plus registration in `Backend/pyproject.toml`) to allow explicit `-m "not mysql"` selection and safe xdist partitioning?
3. Should `pytest-xdist` be added for the SQLite suite, with empirical verification of flake rates for the barrier/timing tests (§7)?
4. Should pytest configuration (`testpaths`, `markers`, `filterwarnings`, `addopts`) be centralized in `Backend/pyproject.toml`?
5. Should `Backend/tests/conftest.py:17-22` stop hard-overriding `DATABASE_URL` (currently an intentional safety default) so CI can supply its own test URL?

---

## 11. Final findings

### Verified facts

- **Discovery:** no pytest config; default `test_*.py` discovery; **82** `test_*.py` modules, **1,392** `def test_` functions, **0** `class Test*`, **317** `@pytest.mark.parametrize`; 4 conftest fixtures + 102 module fixtures, only 1 module-scoped fixture (`test_analysis_run_enqueue_mysql.py:59`).
- **`DATABASE_URL`:** `Backend/tests/conftest.py:11-13` inserts `Backend/` on `sys.path`; `:17-22` sets `DATABASE_URL` (dummy `mysql+pymysql://test_user:test_pass@localhost:3306/test_codevanta`), `APP_ENV`, `DEBUG`, `SQL_ECHO` **before** `:24-25` import `app.core.config`/`app.main`, preventing `Settings()` (`app/core/config.py:72,344`) from requiring `Backend/.env`.
- **SQLite isolation:** all 41 SQLite-creating modules establish per-test isolation (43 in-memory creation sites: 38 function-scoped fixtures + 5 per-test inline/helper sites; plus 1 `tmp_path` file-backed SQLite test at `test_installations_api.py:1115-1201`); no module/session-scoped SQLite engine or shared DB state (§4).
- **MySQL opt-in:** `CODEVANTA_TEST_MYSQL_URL` (`mysql_test_support.py:21`); skips if unset/non-MySQL (`:51-56,64-65`); enforces loopback host, no unix socket, forbidden project DB names, and scratch prefixes (`:25-34,67-102`); `reset_scratch_database` drops all tables (`:115-154`); `run_alembic` invokes `python -m alembic` with 180s timeout (`:156-167`).
- **Markers/skips:** 3 `@pytest.mark.skipif` (Python 3.12+ PEP 695 ×2, 3.11+ `except*` ×1), 2 runtime `pytest.skip` in support helper, 0 xfail, 0 custom markers.
- **External/subprocess:** real subprocesses limited to architecture audit probes (`test_worker_architecture.py:179`, 60s timeout) and opt-in Alembic runs (`mysql_test_support.py:159`); GitHub HTTP and `subprocess.Popen` are mocked to forbid unexpected external calls.

### Reasonable inferences

- `python -m pytest` from `Backend/` with Python 3.14, `requirements-dev.txt` installed, and `CODEVANTA_TEST_MYSQL_URL` unset is the appropriate, safe default CI test command.
- The default SQLite-only suite is likely xdist-safe, but xdist is unsafe with MySQL enabled; MySQL integration tests should run serially in a separate isolated job if adopted.

### Unresolved

- Whether CI will run opt-in MySQL tests, add a `mysql` marker/pytest config, or adopt `pytest-xdist`; exact collected test count (not measured because no test execution was allowed). GitHub Actions Python 3.14 runner availability is independently verified and is not an open question.

---

## 12. Git safety final state (after audit)

- Current branch: `main`
- HEAD commit: `4a8aa0da0e684a82712071498ed4bcd87acf3f7f`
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

Only `docs/engineering/pr-workflow/day-1-m4-backend-test-configuration-audit.md` was added. No tests, builds, installs, or database operations were executed; no secrets were inspected; no Git state-changing operation was run; the report is **not staged or committed**.
