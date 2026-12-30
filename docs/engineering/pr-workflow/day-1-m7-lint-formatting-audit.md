# Codevanta Day 1 — M7: Existing Lint and Formatting Tools Audit

**Repository:** `D:\Codevanta`
**Audit type:** strictly read-only static source inspection; only this single report is created
**Scope:** backend and frontend linting, formatting, and static-analysis tools, their actual configuration, coverage, suppressions, and the smallest GitHub Actions CI gates justified by existing manifests

---

## 1. Audit scope and method

### Git safety baseline (before audit)

- Current branch: `main`
- HEAD commit: `a238413dfabfbe43160ee107c02813de6a8170cc` (M6 report committed)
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

All 10 pre-existing untracked review artifacts and the M1–M6 reports are preserved.

### Method (static inspection only)

- Read `Backend/pyproject.toml`, `Backend/requirements.txt`, `Backend/requirements-dev.txt`, `Backend/app/core/analysis_config.py`, `Backend/app/core/config.py:52-66`, `Backend/app/services/static_analysis_service.py:431-460`, `Backend/tests/test_static_analysis_service.py:138-172`, `Backend/alembic.ini:95-113`, `eslint.config.js`, `package.json`, `README.md`, `.gitignore`.
- Enumerated all 268 tracked files with `git ls-files`; searched for config files (`ruff.toml`, `bandit.yaml`, `mypy.ini`, `.prettierrc`, `setup.cfg`, `tox.ini`, `.pre-commit-config.yaml`, `Makefile`, etc.), documented commands, and suppression comments (`# noqa`, `# nosec`, `# type: ignore`, `# fmt:`, `eslint-disable`, `prettier-ignore`).
- Counted tracked file coverage: 202 `.py` (105 `Backend/app`, 13 `Backend/migrations`, 84 `Backend/tests`) and 27 `.js`/`.jsx` (2 root configs + 25 `src/`).
- **Read-only commands actually executed:** `git branch --show-current`, `git rev-parse HEAD`, `git status --short --branch`, `git ls-files`, `git grep`, `Get-Command` (PATH lookup), `Get-ChildItem` on `.venv/Scripts`, `.venv/Lib/site-packages`, and `.ruff_cache/.gitignore`, and Python/Regex suppression tally over tracked files.
- **Not executed:** `ruff`, `bandit`, `eslint`, `npm run lint`, `npx prettier`, `ruff format`, any `--fix` or auto-format command, or any install. **No lint or format check was run; no pass/fail result is claimed** (§10).

---

## 2. Tool inventory (exact versions from existing manifests)

### Backend (Python)

| Tool | Pinned version | Manifest line | Role / evidence |
|---|---|---|---|
| `ruff` | `0.17.7` | `Backend/requirements.txt:11` | Two roles: (1) project linter using `Backend/pyproject.toml:1-2`; (2) **runtime** subprocess of the analysis engine (`Backend/app/core/config.py:58,60`; `Backend/app/core/analysis_config.py:77,79-80`; `Backend/app/services/static_analysis_service.py:431-446`). Local `.venv/Scripts/ruff.exe` and `.venv/Lib/site-packages/ruff-0.17.7.dist-info` confirm the pin. |
| `bandit` | `1.9.4` | `Backend/requirements.txt:3` | **Runtime** subprocess of the analysis engine (`Backend/app/core/config.py:59`; `Backend/app/core/analysis_config.py:78`; `Backend/app/services/static_analysis_service.py:449-460`). Local `.venv/Scripts/bandit.exe`, `bandit-baseline.exe`, `bandit-config-generator.exe`, and `bandit-1.9.4.dist-info` confirm the pin. |
| `pytest` | `9.2.0` | `Backend/requirements-dev.txt:5` | Test runner (M4); not a lint tool. |

- **Absent on PATH and in all manifests:** `mypy`, `pyright`, `black`, `isort`, `flake8`, `autopep8`, `pylint` (`Get-Command` → none on PATH; no pins in `requirements.txt:1-13` or `requirements-dev.txt:1-5`).
- `Backend/alembic.ini:96-112` contains **commented-out** Alembic template hooks for `black` (`:96-100`) and `ruff` (`:102-112`) — inactive, no active hook section (no `hooks =` outside comments).
- `Backend/requirements-dev.txt:1` includes `-r requirements.txt`, so `python -m pip install -r requirements-dev.txt` installs both `ruff` and `bandit` executables onto PATH alongside `pytest`.

### Frontend (Node.js)

| Tool | Declared range | Locked version | Manifest / lock evidence |
|---|---|---|---|
| `eslint` | `^10.15.0` | `10.16.0` | `package.json:28`; `package-lock.json:1891-1892` |
| `@eslint/js` | `^10.0.1` | `10.0.1` | `package.json:24`; `package-lock.json:380-381` |
| `eslint-plugin-react-hooks` | `^7.1.1` | `7.1.1` | `package.json:29`; `package-lock.json:1950-1951` |
| `eslint-plugin-react-refresh` | `^0.5.8` | `0.5.8` | `package.json:30`; `package-lock.json:1970-1971` |
| `globals` | `^17.14.0` | `17.15.0` | `package.json:31`; `package-lock.json:2285-2286` |

- **Absent:** `prettier`, `eslint-config-prettier`, `eslint-plugin-prettier`, `biome`, `stylelint`, `editorconfig`, `typescript`, or any type-check script (M5 §2, §5). No `.prettierrc`, `.prettierignore`, `.editorconfig`, or `.eslintignore` in tracked files.

---

## 3. Exact configuration and lint/static-analysis commands

### Backend Ruff project configuration

`D:\Codevanta\Backend\pyproject.toml:1-2` — the **only** lint config file in the repository:

```toml
[tool.ruff.lint.flake8-bugbear]
extend-immutable-calls = ["fastapi.Depends"]
```

This single setting configures the `B008` (function call in default argument) exemption for FastAPI dependency injection, but **does not activate the Bugbear `B` rule family**; `B008` is not checked by the ordinary Ruff default selection unless `B` is explicitly selected. There is **no** `[tool.ruff]` section: no `target-version`, `line-length`, `select`, `ignore`, `exclude`, `extend-exclude`, or `format` configuration; no `[tool.bandit]`, `[tool.mypy]`, or `[tool.pytest.ini_options]`. Ruff therefore uses its built-in default selection of exactly `E4`, `E7`, `E9`, and `F` (no `B`, `S`, or `TRY` selection unless explicitly configured or passed via CLI), with the `B008` exemption above configured but inactive under that default selection.

**No documented or scripted backend lint command exists.** `README.md:1` is only `# Codevanta`; no `Makefile`, `noxfile.py`, `tox.ini`, or workflow invokes `ruff` or `bandit`. The natural commands consistent with the existing manifests and config are (§8): from `Backend/`, `ruff check --no-cache .` (automatically loads `Backend/pyproject.toml:1-2`) and `bandit -r app -q -ll`.

### Backend analysis-engine subprocess commands (application behavior, not CI lint)

`Backend/app/services/static_analysis_service.py:431-446` builds Ruff argv:

```text
ruff check --isolated --no-cache --output-format json --target-version py314 --select E4,E7,E9,F,B,S --stdin-filename <file> -
```

Rules come from `APPROVED_RUFF_SELECT = "E4,E7,E9,F,B,S"` (`Backend/app/core/analysis_config.py:9`, `:79`, validated at `:89-90` and `Backend/app/core/config.py:60,295-296`), target `py314` (`:80`, validated `:91-92`). **Critical nuance:** `--isolated` (`:435`, asserted in `Backend/tests/test_static_analysis_service.py:146-161`) ignores `Backend/pyproject.toml`, so the analysis engine does **not** inherit the `fastapi.Depends` B008 exemption; it runs on untrusted submitted source via stdin, not on this repository. Inline `# noqa` comments are still honored by Ruff.

`Backend/app/services/static_analysis_service.py:449-460` builds Bandit argv:

```text
bandit -q -f json --severity-level all --confidence-level all -
```

No `--configfile` is used (asserted at `Backend/tests/test_static_analysis_service.py:165-171`). This is application runtime behavior on submitted code, **not** a CI lint invocation for the repository.

### Frontend ESLint configuration and command

`D:\Codevanta\eslint.config.js:1-21` — ESLint 10 flat config:

- `globalIgnores(['dist'])` (`:8`)
- `files: ['**/*.{js,jsx}']` (`:10`)
- `extends` (`:11-15`): `js.configs.recommended` (`:12`), `reactHooks.configs.flat.recommended` (`:13`), `reactRefresh.configs.vite` (`:14`)
- `languageOptions` (`:16-19`): `globals: globals.browser` (`:17`), `parserOptions: { ecmaFeatures: { jsx: true } }` (`:18`)
- No custom `rules` object, no `ignorePatterns` beyond `dist`, no `--fix` or `--max-warnings` invocation.

`D:\Codevanta\package.json:9` — `"lint": "eslint ."`. Default ESLint exit behavior: **errors → non-zero exit (CI fails); warnings → exit 0 unless `--max-warnings 0` is added**. No `format` / `lint:fix` / `typecheck` script exists (`:6-11`).

---

## 4. File coverage and exclusions

| Tool | Invocation | Files scanned | Exclusions |
|---|---|---|---|
| Ruff (project lint) | `ruff check --no-cache .` from `Backend/` | 202 tracked `.py` files (105 `Backend/app`, 13 `Backend/migrations`, 84 `Backend/tests`) | Ruff defaults skip `.git/`, `.venv/`, `__pycache__/`, `.pytest_cache/`, `.ruff_cache/`, `node_modules/`, `build/`, `dist/`; no custom `exclude` in `Backend/pyproject.toml:1-2`. `--no-cache` avoids creating `.ruff_cache/`. |
| Bandit (recommended CI) | `bandit -r app -q -ll` from `Backend/` | 105 `.py` files under `Backend/app/` | Explicit target excludes `Backend/tests/` (84 files) and `Backend/migrations/` (13 files) by design; no `bandit` config file exists, so no custom exclude list. |
| ESLint (frontend) | `npm run lint` → `eslint .` from repo root | 27 tracked `.js`/`.jsx` files (2 root configs + 25 `src/` files); `files: ['**/*.{js,jsx}']` (`eslint.config.js:10`) | `globalIgnores(['dist'])` (`:8`); ESLint flat config's built-in ignores (`.git/`, `node_modules/`). Flat config does **not** automatically read `.gitignore`; `.txt`/`.patch` review artifacts are not matched by the `.js`/`.jsx` glob. No `.css`, `.html`, `.json`, `.md`, or `.py` files are linted. |

**Cache/gitignore note:** root `.gitignore` has `node_modules/` (`:12`), `dist/` (`:13`), `__pycache__/` (`:18`), `.pytest_cache/` (`:34`), but **no `.ruff_cache/`** (M1 §7). `.ruff_cache/.gitignore:2` (`*`) self-ignores the generated cache locally; `--no-cache` avoids creating it in CI. Root `.gitignore` also lacks `.eslintcache` (not produced by `eslint .` without `--cache`).

---

## 5. Suppression comments, ignores, and known exceptions

**Backend Python (tracked files, exact tally):**

- **46 `# noqa` lines** — `BLE001` (41 lines), `TRY004` (4 lines), `F401` (1 line); 3 of the `BLE001` lines also cite `S110`. Representative examples:
  - `Backend/app/core/config.py:90,112` (`# noqa: TRY004`), `Backend/app/worker/contracts.py:98`, `Backend/app/worker/lease.py:51`
  - `Backend/app/core/logging.py:203`, `Backend/app/services/analysis_persistence_service.py:98,171,200,257,279,333,452,489`, `Backend/app/services/static_analysis_service.py:580,614`, `Backend/app/worker/timeout.py:178,187,212` (`# noqa: BLE001` / `BLE001, S110`)
  - `Backend/migrations/env.py:6` (`import app.models  # noqa: F401`)
  - `Backend/tests/mysql_test_support.py:138` and 13 other test files (`BLE001` in thread/DB exception handlers)
  - **Important:** these `# noqa` comments do **not** prove that `BLE001`, `TRY004`, or `S110` are enabled by the current project lint command (`ruff check --no-cache .`), whose default selection is exactly `E4`, `E7`, `E9`, and `F`; only `F401` falls within that default selection. `BLE001` (Bugbear `B`) and `S110` (`S`) **are** included in the analysis engine's explicit Ruff selection `E4,E7,E9,F,B,S` (`Backend/app/core/analysis_config.py:9,79`; `Backend/app/services/static_analysis_service.py:441-442`), whereas `TRY004` (`TRY` family) is **not** in that selection and is not part of Ruff's ordinary default selection. The origin or enforcement history of the `TRY004` suppressions is **unverified**; nothing in the repository establishes that the analysis engine enforces `TRY004`.
- **0 `# nosec` comments** — no Bandit inline suppressions anywhere in tracked files.
- **223 `# type: ignore[...]` comments** — concentrated in `Backend/tests/` (e.g. `test_analysis_run_handler_orchestration.py:16`, `test_worker_discovery.py:16`, `test_worker_registry.py:14`, `test_worker_timeout.py:13`) and `Backend/app/services/static_analysis_service.py` (8). These are **inert** today because neither mypy nor pyright is installed or configured; they document intended typing exceptions for a future type checker.
- **0 `# fmt: off` / `# fmt: skip`** comments.
- Config-level exception: `Backend/pyproject.toml:1-2` (`extend-immutable-calls = ["fastapi.Depends"]`) configures the `B008` exemption without activating the Bugbear `B` rule family; `B008` is not checked by the default selection (`E4`, `E7`, `E9`, `F`) unless explicitly selected.
- Inactive template: `Backend/alembic.ini:96-112` commented `black` / `ruff` hooks.

**Frontend JS/JSX (tracked files):**

- **0 `eslint-disable`**, **0 `eslint-disable-next-line`**, **0 `prettier-ignore`** comments. No frontend suppressions exist.

---

## 6. Formatting enforcement

- **Neither backend nor frontend enforces formatting.** No `ruff format --check`, `black --check`, `prettier --check`, `isort --check`, or equivalent command is configured in any manifest, script, or config file.
- Backend has no `[tool.ruff.format]` settings in `Backend/pyproject.toml:1-2`; Alembic's `black` hook is commented out (`Backend/alembic.ini:96-100`).
- Frontend has no Prettier or formatting package in `package.json:23-33` / `package-lock.json`, and no `format` script in `package.json:6-11`.
- **Note:** `ruff` and `bandit` are available locally (via `.venv`), so `ruff format --check` *could* be added later without a new dependency, but that would introduce a new formatting policy and is **not** currently enforced. Same for `npm run lint -- --fix` (would need explicit decision).

---

## 7. Backend/frontend differences and CI implications

| Aspect | Backend | Frontend |
|---|---|---|
| Tool chain | `ruff==0.17.7`, `bandit==1.9.4` (`Backend/requirements.txt:3,11`); both **runtime** deps because the analysis engine spawns them | `eslint@10.16.0` + 4 helper packages, all **devDependencies** (`package.json:24,28-31`) |
| Config file | `Backend/pyproject.toml:1-2` (one B008 exemption only) | `eslint.config.js:1-21` (3 rulesets, browser globals, `dist` ignore) |
| Runnable script | **None** — commands must be written in CI | `npm run lint` → `eslint .` (`package.json:9`) |
| Rule policy | Ruff default selection `E4,E7,E9,F` (+ `Backend/pyproject.toml:1-2` B008 exemption config, which does not activate `B`); `--select E4,E7,E9,F,B,S` only in analysis engine; Bandit defaults when no config | `@eslint/js` recommended + React Hooks recommended + React Refresh Vite |
| Suppressions | 46 `# noqa`, 223 inert `# type: ignore`, 0 `# nosec` | 0 `eslint-disable` |
| Formatting | Absent | Absent |
| CI working directory | `Backend/` (M2 §123, M4) | Repo root `D:\Codevanta` (M2 §123, M5, M6) |
| Install step | `python -m pip install -r requirements-dev.txt` from `Backend/` (installs ruff, bandit, pytest; M3 §155) | `npm ci` at repo root (M5 §4) |
| Node/Python runtime | Python 3.14 per M3 evidence (`Backend/requirements.txt:1`, `py314` invariant) | Node 24 recommended per M5 §3 (inference from locked `engines.node`) |

**CI implications:**
1. There is currently **no GitHub Actions workflow** (M2), so **no lint check is configured to fail CI**. `npm run lint` fails on ESLint errors by default, but nothing invokes it automatically; backend Ruff/Bandit have no scripted invocation at all.
2. The repo has two distinct check roots (`Backend/` vs repo root), so CI needs explicit `working-directory` per job/step (M2 §123).
3. Backend `ruff` and `bandit` must be on PATH for both CI lint and the analysis engine's subprocess contract (`Backend/app/core/config.py:58-59`); installing `requirements-dev.txt` satisfies both.
4. Existing `# noqa` suppressions (41 `BLE001`, 4 `TRY004`, 1 `F401`, 3 `S110`) do **not** prove that `BLE001`/`TRY004`/`S110` are enabled by the current project lint command: its Ruff default selection is exactly `E4`, `E7`, `E9`, and `F`, so only `F401` is active there. They indicate rules that were enforced by other/broader runs (such as the analysis engine's explicit `--select E4,E7,E9,F,B,S`), so adding a separate Bandit gate and/or explicitly selecting `B`/`TRY`/`S` in CI would be a policy change — and **whether any of these pass cleanly is unverified** (§10).
5. `Backend/pyproject.toml` is only read by `ruff check` when run from `Backend/` (or with `--config`); running `ruff check Backend` from the repo root also discovers `Backend/pyproject.toml` for those files, but `Backend/` as working directory is cleaner and aligns with M4's `python -m pytest` recommendation.

---

## 8. Recommended smallest meaningful lint gates (no new tools)

**Backend job** — working directory `Backend/`, Python 3.14:

```text
python -m pip install -r requirements-dev.txt
ruff check --no-cache .
bandit -r app -q -ll
```

**Frontend job** — working directory repo root (`D:\Codevanta`), Node.js 24:

```text
npm ci
npm run lint
```

**Why this is the smallest meaningful set:**
- Uses **only already-pinned tools** (`ruff==0.17.7`, `bandit==1.9.4`, `eslint@10.16.0` + plugins); adds no formatter, type checker, or new dependency.
- `ruff check --no-cache .` uses Ruff's default selection of exactly `E4`, `E7`, `E9`, and `F`, scans all 202 tracked Python files, and avoids `.ruff_cache` creation (which is not explicitly gitignored). `Backend/pyproject.toml:1-2` configures the `B008` exemption, but that setting does not activate the `B` rule family and `B008` is not checked unless explicitly selected.
- `bandit -r app -q -ll` applies a security gate to production application code (105 files) without pulling test fixtures into security findings; `-ll` reports medium and high severity, avoiding low-severity noise. **Alternative:** to mirror the analysis engine's `--severity-level all --confidence-level all` (`Backend/app/services/static_analysis_service.py:455-458`), use `bandit -r app -q -f txt --severity-level all --confidence-level all`; this is stricter and may surface more findings. There are no `# nosec` suppressions to reconcile either way.
- `npm run lint` uses the existing script and flat config with zero changes; it fails CI on ESLint errors (warnings alone do not fail unless `--max-warnings 0` is added — a policy decision).
- **Not recommended for the first gate:** `ruff format --check`, `prettier --check`, `mypy`, `pyright`, `npm run lint -- --fix`, or `--select E4,E7,E9,F,B,S` on the repo (the latter is the application's analysis-engine policy, not a declared CI lint policy).

---

## 9. Risks and unresolved decisions

**Risks:**
- **Unverified pass status:** no `ruff`, `bandit`, or `eslint` command was executed; existing violations could break a first CI run (especially `ruff check` with its default selection of exactly `E4`, `E7`, `E9`, and `F`, and `bandit -ll` on `Backend/app`).
- **Ruff policy ambiguity:** `Backend/pyproject.toml:1-2` only configures the `B008` exemption without activating the Bugbear `B` rule family (`B008` is not checked by the default selection `E4,E7,E9,F` unless explicitly selected); existing `BLE001`/`TRY004`/`S110` `# noqa` comments therefore do not show those rules are active under the current project lint command. By contrast, the application's analysis engine fixes `--select E4,E7,E9,F,B,S` with `--isolated` (`Backend/app/core/analysis_config.py:9,79`; `Backend/app/services/static_analysis_service.py:435,442`). CI lint and product analysis use different Ruff policies by design.
- **Inert type-ignore comments:** 223 `# type: ignore` comments imply typing intent but no type checker exists; they provide no CI signal today.
- **No formatting standard:** contributors have no enforced Python or JS formatting rules; style drift is likely.
- **Cache ignore gap:** `.ruff_cache/` is only self-ignored, not in root `.gitignore` (M1 §7); a plain `ruff check .` in CI would create it unless `--no-cache` is used.
- **Warnings vs errors:** ESLint defaults allow warnings to pass; no `--max-warnings 0` is configured.

**Decisions required:**
1. Adopt the exact 3-lint-command gate in §8, or start with a subset (e.g. `npm run lint` + `ruff check --no-cache .` only)?
2. Should Bandit use `-ll` (medium/high) or mirror the analysis engine's `--severity-level all --confidence-level all`?
3. Should CI Ruff mirror `APPROVED_RUFF_SELECT = "E4,E7,E9,F,B,S"` instead of Ruff's default `E4,E7,E9,F` selection, and should `target-version = "py314"` be added to `Backend/pyproject.toml`?
4. Should ESLint warnings fail CI (`--max-warnings 0`)?
5. Should formatting be enforced later (`ruff format --check` and/or Prettier), and should `.ruff_cache/` be added explicitly to root `.gitignore`?
6. Should `# type: ignore` comments be backed by mypy/pyright eventually, or remain documentation only?

---

## 10. Explicit verification status

| Check | Status | Basis |
|---|---|---|
| Git baseline and preserved untracked artifacts | **Verified** | `git status --short --branch`, `git rev-parse HEAD` |
| Pinned tool versions | **Verified statically** | `Backend/requirements.txt:3,11`, `Backend/requirements-dev.txt:1,5`, `package.json:24,28-31`, `package-lock.json:380-381,1891-1892`, `.venv` dist-info |
| Exact config files and rules | **Verified statically** | `Backend/pyproject.toml:1-2`, `eslint.config.js:1-21`, `package.json:9` |
| Analysis-engine subprocess argv | **Verified statically** | `Backend/app/services/static_analysis_service.py:431-460`, `Backend/tests/test_static_analysis_service.py:143-171` |
| Suppression counts (46 `# noqa`, 223 `# type: ignore`, 0 `# nosec`, 0 `eslint-disable`) | **Verified statically** | Regex tally across all 268 tracked files |
| File coverage counts (202 `.py`, 27 `.js`/`.jsx`) | **Verified statically** | `git ls-files` |
| `ruff check` passes on repository | **NOT executed / unverified** | No lint run |
| `bandit` passes on `Backend/app` | **NOT executed / unverified** | No lint run |
| `npm run lint` passes | **NOT executed / unverified** | No lint run |
| Formatting check passes | **NOT applicable / not configured** | No formatter configured |

---

## 11. Final audit verdict

**Verdict: two usable, pinned lint toolchains already exist — Ruff 0.17.7 + Bandit 1.9.4 for Python and ESLint 10.16.0 with React plugins for JS/JSX — but neither is wired into CI and no formatting is enforced anywhere.**

The smallest meaningful CI lint gates require **no new tools**: `ruff check --no-cache .` and `bandit -r app -q -ll` from `Backend/`, and `npm run lint` from the repository root. Existing suppression hygiene is solid on the frontend (zero disables) and documented on the backend (46 targeted `# noqa`, zero `# nosec`, 223 inert `# type: ignore`). Because no lint command was executed, the current clean/violating state of the codebase is **unverified**; the first CI run (or an explicitly authorized local check) will establish the baseline.

---

## 12. Final Git safety state (after audit)

- Current branch: `main`
- HEAD commit: `a238413dfabfbe43160ee107c02813de6a8170cc`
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

Only `docs/engineering/pr-workflow/day-1-m7-lint-formatting-audit.md` was added (shown as `?? docs/` by Git). All 10 pre-existing untracked review artifacts are untouched; no source, config, manifest, lockfile, or GitHub setting was modified; no install, lint, auto-fix, format, branch, commit, or push was executed.
