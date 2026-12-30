# Codevanta Day 1 — M2: Audit Existing GitHub Actions Workflows

**Repository:** `D:\Codevanta`
**Audit type:** strictly read-only inspection, except creation of this single M2 report
**Scope:** independent verification of `.github/` and GitHub Actions / CI automation state; no M3 work, no workflow creation, no Git state changes

---

## 1. Git safety baseline (before audit)

- Current branch: `main`
- HEAD commit: `1ef214e6b8ac5b897452aa0659fc37f55b87a116` (`1ef214e docs(ci): audit repository structure for PR workflow`)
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

All 10 pre-existing untracked review artifacts and the M1 report (`docs/engineering/pr-workflow/day-1-m1-repository-structure-audit.md`, tracked at `1ef214e`) are present and untouched.

---

## 2. Audit scope and methods

All commands were read-only PowerShell / Git inspection commands executed with working directory `D:\Codevanta`:

| Check | Command / method | Purpose |
|---|---|---|
| `.github/` existence | `Test-Path -LiteralPath '.github'`; `Test-Path -LiteralPath '.github\workflows'`; `Get-ChildItem -Force -LiteralPath '.github' -ErrorAction SilentlyContinue` | Direct presence check for directory and workflows subdirectory |
| Tracked workflow paths | `git ls-files \| Where-Object { $_ -match '^\.github/\|workflows?/\|dependabot\|codeql\|\.ya?ml$\|Dockerfile\|docker-compose\|Makefile\|Jenkinsfile\|azure-pipelines\|\.gitlab-ci' }` | Index-level check of all tracked CI/automation paths |
| Git tree / history | `git ls-tree -r --name-only HEAD -- .github`; `git log --all --oneline -- .github` | Verify no `.github/` content in HEAD or any commit history |
| Ignore status | `git check-ignore -v .github .github/workflows/ci.yml`; `git status --short --ignored -- .github` | Verify `.github/` is neither ignored nor hiding untracked workflow files |
| Working-tree YAML / automation files | `Get-ChildItem -Recurse -Force -File` filtered to `.yml`/`.yaml` and exact-case names (`Dockerfile`, `docker-compose`, `Makefile`, `Jenkinsfile`, `azure-pipelines`, `CODEOWNERS`, `CONTRIBUTING`, `SECURITY`, `FUNDING`, `LICENSE`, `action.yml`, `dependabot.yml`, `.travis.yml`, `.gitlab-ci.yml`, `.pre-commit-config.yaml`), excluding `.venv`, `node_modules`, `.pytest_cache`, `.ruff_cache`, `__pycache__` | Check for CI configuration outside `.github/` without repeating the full M1 directory audit |
| Repository automation files | `Get-ChildItem -Force -File` matching `CODEOWNERS`, `CONTRIBUTING`, `SECURITY`, `LICENSE`, `FUNDING`, `dependabot`, `action`; `git ls-files` filtered for `ci/`, `workflows/`, `actions/`, `dependabot`, `codeql`, `automation`, `workflow`, `github` | Check for GitHub templates, community health files, and reusable actions |
| Documentation references | Ripgrep across `README.md`, `Backend/AUTHENTICATION.md`, `Backend/docs/`, `docs/engineering/pr-workflow/day-1-m1-repository-structure-audit.md` for `github actions`, `actions/checkout`, `continuous integration`, `dependabot`, `codeql`, `codecov`, `branch protection`, `issue template`, `pull request template`, `workflow_dispatch`, `runs-on`, `.github/`, `ci workflow`, `ci pipeline` | Verify documented workflow references |
| Local tooling evidence | `package.json:6-11`; `Backend/pyproject.toml`; `Backend/alembic.ini`; `Backend/tests/conftest.py` | Identify what automation-adjacent commands exist locally |

No secrets, `.env` files, credentials, or external services were accessed. No tests or builds were executed.

---

## 3. Exact discovered workflow/configuration paths

**GitHub Actions workflow files (`.github/workflows/*.yml`, `*.yaml`): none.**

**Reusable workflows, composite actions, Dependabot, CodeQL, community health files: none.**

| Category | Expected path(s) | Result |
|---|---|---|
| Workflows | `.github/workflows/*.yml`, `.github/workflows/*.yaml` | Absent (`.github/` does not exist) |
| Reusable workflows | `.github/workflows/*.yaml` with `workflow_call` | Absent |
| Composite actions | `.github/actions/*/action.yml` or `action.yaml` | Absent |
| Dependabot | `.github/dependabot.yml`, `.github/dependabot.yaml` | Absent |
| CodeQL / code scanning | `.github/workflows/*codeql*`, `.github/codeql/*` | Absent |
| Issue / PR templates | `.github/ISSUE_TEMPLATE/*`, `.github/PULL_REQUEST_TEMPLATE*` | Absent |
| Community health | `CODEOWNERS`, `CONTRIBUTING.md`, `SECURITY.md`, `FUNDING.yml`, `LICENSE` | Absent |
| Other CI systems | `.gitlab-ci.yml`, `azure-pipelines.yml`, `Jenkinsfile`, `.travis.yml`, `circle.yml` | Absent |
| Containers / local automation | `Dockerfile*`, `docker-compose*`, `Makefile`, `.pre-commit-config.yaml`, `tox.ini`, `noxfile.py`, `pytest.ini`, `setup.cfg` | Absent |

**Git evidence:** `git ls-tree -r --name-only HEAD -- .github` returned empty; `git log --all --oneline -- .github` returned empty (no `.github/` in history on any ref); `git check-ignore -v .github .github/workflows/ci.yml` returned no ignore rule; `git status --short --ignored -- .github` returned no ignored or untracked entries. The only tracked files matching YAML/automation patterns in `git ls-files` were `Backend/alembic.ini`, `Backend/pyproject.toml` (tool configs, not CI), and `docs/engineering/pr-workflow/day-1-m1-repository-structure-audit.md` (M1 documentation mentioning `.github/` as absent).

The `github`-named tracked file matches from `git ls-files` are application source/test files for the GitHub App integration — `Backend/app/services/github_api_client.py`, `Backend/app/services/github_app_service.py`, `Backend/app/services/github_user_service.py`, `Backend/app/services/github_webhook_service.py`, `Backend/app/models/github_installation.py`, `Backend/app/models/github_oauth_token.py`, `Backend/tests/test_github_*.py`, `Backend/migrations/versions/a4d9e65c3b21_add_github_oauth_tokens_and_user_sessions.py`, and `Backend/app/core/security.py` — **not** GitHub Actions automation.

---

## 4. Existing CI capabilities

**None.** No GitHub Actions workflow, reusable workflow, composite action, Dependabot config, or other CI configuration exists in the working tree, HEAD tree, or git history of `.github/`.

Existing **local** automation-adjacent capabilities (not CI):

- `D:\Codevanta\package.json:6-11` — npm scripts `dev` (`vite`), `build` (`vite build`), `lint` (`eslint .`), `preview` (`vite preview`); no `test` script.
- `D:\Codevanta\eslint.config.js` — frontend ESLint flat config (ignores `dist`).
- `D:\Codevanta\Backend\pyproject.toml:1-2` — Ruff flake8-bugbear `extend-immutable-calls = ["fastapi.Depends"]`; no project metadata or pytest configuration section.
- `D:\Codevanta\Backend\requirements.txt:1-13` and `Backend/requirements-dev.txt:1-5` — pinned Python runtime and dev/test dependencies (12 pinned in requirements.txt, including Ruff and Bandit tooling; `-r requirements.txt`, `httpx2==2.18.1`, `pytest==9.2.0` in requirements-dev.txt).
- `D:\Codevanta\Backend\tests\conftest.py:10-22` — inserts `Backend/` into `sys.path` and sets safe default `DATABASE_URL`, `APP_ENV`, `DEBUG`, `SQL_ECHO` before importing `app.*`.
- `D:\Codevanta\Backend\tests\mysql_test_support.py:21-34` — opt-in MySQL integration test guard (`CODEVANTA_TEST_MYSQL_URL`, loopback-only, scratch database prefixes `codevanta_enqueue_test_` / `codevanta_migration_test_`, forbids `codevanta_db` / `codevanta`).
- `D:\Codevanta\Backend\alembic.ini:8,89` and `Backend/migrations/env.py:19-49` — Alembic script location and `settings.DATABASE_URL`-driven configuration.

These are runnable locally but provide no automated pull-request checks, status checks, or release automation.

---

## 5. Missing CI capabilities

- **Automated PR validation:** no workflow triggered on `pull_request` or `push` to run frontend lint/build or backend lint/test.
- **Workflow skeleton:** no `.github/workflows/` directory, no `workflow_dispatch` or reusable workflow scaffolding.
- **Dependency automation:** no Dependabot configuration for npm or pip.
- **Security/code scanning:** no CodeQL, Bandit-in-CI, secret scanning config, or branch-protection-as-code.
- **Templates and policy files:** no PR/issue templates, `CODEOWNERS`, `CONTRIBUTING.md`, or `SECURITY.md`.
- **Environment/secret strategy:** no `.env.example` or CI secret-injection contract; `Backend/.env` is ignored and was not inspected.
- **Container/build/deploy automation:** no Dockerfile, compose file, or deployment manifest.

---

## 6. Workflow-related references in README and existing documentation

| Document | Finding |
|---|---|
| `D:\Codevanta\README.md:1` | Single line `# Codevanta`; no CI, badge, setup, test, or workflow references. |
| `D:\Codevanta\Backend\AUTHENTICATION.md:1-47` | Browser auth and CSRF integration guide; no GitHub Actions/CI references. |
| `D:\Codevanta\Backend\docs\architecture\` (13 `.md` files) | Application architecture/ADR contracts (job lifecycle, enqueue, discovery, claiming, model, migration, analysis-run handler, repo-snapshot-sync handler, worker gap analysis). No CI workflow or GitHub Actions references. A grep hit on `.github` in `repo-snapshot-sync-handler-contract.md:271` is a false positive from `Repository.github_repo_id`, not a workflow path. |
| `D:\Codevanta\docs\engineering\pr-workflow\day-1-m1-repository-structure-audit.md:161-169,187` | M1 documents the same conclusion: "None exist" — no `.github/`, no CI workflow, templates, container definitions, or automation scripts; flags this as issue #1 for future CI implementation. M1 was not modified by this audit. |

There is no documentation describing desired CI checks, required status checks, runner OS, or PR workflow gates.

---

## 7. Evidence-based conclusions and implications for the future PR workflow

1. **Independent confirmation of M1:** GitHub Actions state is empty — verified at the working-tree level (`Test-Path`), git index (`git ls-files`), HEAD tree (`git ls-tree`), history of `.github/` (`git log --all`), and ignore rules (`git check-ignore`). No workflow YAML exists anywhere in the repository source tree.
2. **Greenfield PR workflow:** the future PR workflow must create `.github/workflows/` and all associated configuration from scratch; there is no reusable workflow, composite action, or template to extend.
3. **Two distinct check surfaces:** frontend checks are rooted at the repo root (`package.json:6-10`: `npm ci`, `npm run lint`, `npm run build`), while backend checks are rooted at `Backend/` (`pytest`, Ruff, Bandit via `Backend/requirements.txt` / `requirements-dev.txt`). CI will need explicit working directories and safe environment defaults (`Backend/tests/conftest.py:10-22`).
4. **MySQL service boundary:** backend opt-in MySQL tests require a loopback MySQL instance and scratch database prefix via `CODEVANTA_TEST_MYSQL_URL` (`Backend/tests/mysql_test_support.py:21-34`); the PR workflow must decide whether to provide a service container or keep those tests opt-in, and must never aim destructive scratch tests at a shared database.
5. **Secret hygiene:** no `.env.example` exists and `Backend/.env` is ignored. CI must inject `DATABASE_URL` and any GitHub App credentials through secrets, never through committed config (`Backend/alembic.ini:89` intentionally leaves `sqlalchemy.url` empty).
6. **Artifact safety for future CI commands:** the 10 untracked root/`Backend/` review artifacts are not gitignored; future CI recipes must avoid `git add -A` / `git clean -fd` on developer workspaces until the user disposes of those artifacts.

---

## 8. Open questions for subsequent microtasks

- Which events and branches should trigger the first PR workflow (`pull_request`, `push` to `main`, `workflow_dispatch`)?
- Which checks are required for the first meaningful PR gate: frontend `lint` + `build`, backend Ruff/Bandit + `pytest`, or a subset?
- What Python and Node versions should the runners pin (`Backend/requirements.txt:1` comments Python 3.14; `package.json` declares no `engines`)?
- Should CI provision a loopback MySQL service for opt-in MySQL tests, and with which scratch database credentials?
- Should Dependabot, PR/issue templates, `CODEOWNERS`, or `.env.example` be introduced, and in what order?
- Is `.ruff_cache/` to be added explicitly to root `.gitignore`, and what is the intended disposition of the 10 untracked review artifacts and `Backend/review_phase5.txt`?

---

## 9. Git safety final state (after audit)

- Current branch: `main`
- HEAD commit: `1ef214e6b8ac5b897452aa0659fc37f55b87a116`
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

`?? docs/` contains only the new M2 report alongside the existing M1 report. No Git state-changing operation was performed; the M2 report is **not staged or committed**; the M1 report and all 10 pre-existing untracked review artifacts are preserved unchanged.
