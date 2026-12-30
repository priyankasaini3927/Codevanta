# Codevanta Day 1 — M5: Frontend Dependencies and Node.js Version Audit

**Repository:** `D:\Codevanta`
**Audit type:** strictly read-only source inspection; only this single report is created
**Scope:** root frontend `package.json`, `package-lock.json`, Node.js/npm version indicators, frontend tooling, test presence, and CI suitability

---

## 1. Audit scope and Git safety baseline

### Git safety baseline (before audit)

- Current branch: `main`
- HEAD commit: `5b265340c5a126dc58e7118aaf02579001b24e8c`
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

All 10 pre-existing untracked review artifacts and the M1–M4 reports are preserved.

### Methods: static inspection versus commands actually executed

- **Static source inspection:** read `D:\Codevanta\package.json`, `package-lock.json`, `vite.config.js`, `eslint.config.js`, `index.html`, `src\main.jsx`, `src\services\api.js`, `README.md`, `.gitignore`; parsed both JSON manifests read-only with Python; scanned all 26 tracked `.js`/`.jsx` files for dependency imports and environment-variable usage; checked tracked files for version/test/tooling indicators.
- **Read-only commands actually executed:** `git branch --show-current`, `git rev-parse HEAD`, `git status --short --branch`, `git ls-files`, `node --version`, `npm --version`, and file-existence checks (`Test-Path`) for `.nvmrc`, `.node-version`, `.npmrc`, `node_modules`, `dist`, `.env*`.
- **Not executed:** `npm install`, `npm ci`, `npm run build`, `npm run lint`, `npm test`, any Vite/ESLint command, or any command that could modify `package-lock.json`. No source/config file was modified.

---

## 2. Exact dependency and script findings

Source: `D:\Codevanta\package.json:1-34` — `name: "CodeVanta-frontend"`, `version: "0.0.0"`, `private: true`, `"type": "module"` (`:2-5`). No `engines`, `volta`, or `packageManager` field exists.

### Scripts (`package.json:6-11`)

| Script | Command | Notes |
|---|---|---|
| `dev` | `vite` | Local dev server |
| `build` | `vite build` | Production build |
| `lint` | `eslint .` | Lints `.js`/`.jsx` per `eslint.config.js:10` |
| `preview` | `vite preview` | Serves built output |
| *(none)* | — | **No `test` script, no `typecheck` script, no `format` script** |

### Runtime dependencies (`package.json:12-22`) — 9 entries, all caret ranges

| Package | Range | Locked version (`package-lock.json`) | Source usage (verified) |
|---|---|---|---|
| `@tailwindcss/vite` | `^4.3.5` | `4.3.5` (`:1213-1214`) | `vite.config.js:4,9` (Vite plugin) |
| `axios` | `^1.22.0` | `1.22.0` | `src\services\api.js:2,4` (`axios.create`) |
| `lucide-react` | `^1.88.0` | `1.88.0` | 12 matches across `src\components\AppLayout.jsx:15`, `src\pages\*.jsx` (icons) |
| `react` | `^19.3.1` | `19.3.1` | `src\main.jsx:1`, hooks/JSX across `src\` |
| `react-dom` | `^19.3.1` | `19.3.1` | `src\main.jsx:2` (`react-dom/client`) |
| `react-icons` | `^5.7.0` | `5.7.0` | 5 matches across `src\components\AppLayout.jsx:16`, `src\pages\Dashboard.jsx:11-12`, `Repositories.jsx:18`, `Settings.jsx:25` |
| `react-router-dom` | `^7.18.7` | `7.18.7` (`:3212-3213`) | `src\App.jsx:2` and 6 other `src\` modules |
| `recharts` | `^3.11.3` | `3.11.3` | `src\pages\Reports.jsx:28` |
| `tailwindcss` | `^4.3.5` | `4.3.5` | `src\index.css:1` (`@import "tailwindcss";`) |

### Development dependencies (`package.json:23-33`) — 9 entries, all caret ranges

| Package | Range | Locked version (`package-lock.json`) | Source usage (verified) |
|---|---|---|---|
| `@eslint/js` | `^10.0.1` | `10.0.1` (`:380-381`) | `eslint.config.js:1,12` |
| `@types/react` | `^19.3.0` | `19.3.3` (`:1311-1312`, `devOptional: true`) | **No TypeScript source or type import in tracked files** |
| `@types/react-dom` | `^19.3.0` | `19.3.0` (`:1321-1322`, `dev: true`) | **No TypeScript source or type import in tracked files** |
| `@vitejs/plugin-react` | `^6.3.0` | `6.3.1` (`:1337-1338`) | `vite.config.js:3,8` |
| `eslint` | `^10.15.0` | `10.16.0` (`:1891-1892`) | `eslint.config.js:5` (`defineConfig`, `globalIgnores`); `npm run lint` |
| `eslint-plugin-react-hooks` | `^7.1.1` | `7.1.1` | `eslint.config.js:3,13` |
| `eslint-plugin-react-refresh` | `^0.5.8` | `0.5.8` | `eslint.config.js:4,14` |
| `globals` | `^17.14.0` | `17.15.0` | `eslint.config.js:2,17` (`globals.browser`) |
| `vite` | `^8.4.0` | `8.4.1` (`:3498-3499`) | `vite.config.js:2`, scripts `dev`/`build`/`preview` |

**Missing or suspicious items (verified facts, no assumption of intent):**
- **`@types/react` and `@types/react-dom` are unused dev pins:** zero `.ts`/`.tsx`/`.mts`/`.cts` files in tracked files; `typescript` is absent from `package.json` and `package-lock.json`.
- **No `engines` field** in `package.json:1-34`, so npm does not enforce any Node.js version for this project.
- All 9 runtime dependencies are genuinely imported by tracked source or Vite config; no obviously missing runtime import was found in the 26 tracked JS/JSX files. `src\services\issueService.js` is an empty file (0 lines), consistent with M1, but is not a dependency issue.

---

## 3. Node.js/npm version evidence

**No explicit Node.js pin exists in the repository:**

- `package.json:1-34` has no `engines`, `volta`, or `packageManager`.
- No `.nvmrc`, `.node-version`, `.npmrc`, or Volta configuration in tracked files or at the repository root (verified via `git ls-files` and `Test-Path`).
- `README.md:1` is only `# Codevanta`; `docs/engineering/pr-workflow/day-1-m1-repository-structure-audit.md:177` explicitly notes "`package.json` lacks `engines`"; M1/M2/M3/M4 reports contain no Node.js version declaration.
- **Commands actually executed:** `node --version` → `v24.18.0`; `npm --version` → `11.16.0`. These are local toolchain facts, **not** project declarations.

**Node.js requirements inferred from locked dependency `engines.node` fields (static lockfile inspection):**

| Constraint | Representative locked packages (`package-lock.json`) | Implication |
|---|---|---|
| `^20.19.0 \|\| ^22.13.0 \|\| >=24` | `eslint@10.16.0` (`:1936`), `@eslint/js@10.0.1` (`:387`), `@eslint/config-array@0.23.7` (`:351`), `@eslint/config-helpers@0.7.0` (`:364`), `@eslint/core@1.2.1` (`:377`), `@eslint/object-schema@3.0.5` (`:408`), `@eslint/plugin-kit@0.7.3` (`:422`), `eslint-scope@9.1.2` (`:1993`), `eslint-visitor-keys@5.0.1` (`:2006`), `espree@11.2.0` (`:2024`) | Strictest common constraint among non-optional packages — excludes Node 18 and Node 21/23 |
| `^20.19.0 \|\| >=22.12.0` | `vite@8.4.1` (`:3514`), `@vitejs/plugin-react@6.3.1` (`:1347`), `rolldown@1.3.4` and 17 platform bindings | Slightly looser than ESLint's constraint |
| `>=20.0.0` | `react-router-dom@7.18.7` (`:3221`) | Minimum Node 20 |
| `^20.19.0 \|\| ^22.13.0 \|\| >=23.5.0` | Optional `@napi-rs/wasm-runtime@1.2.2` (`:1155`) under `@tailwindcss/oxide-wasm32-wasi` | Optional WASM fallback only |

Other packages declare lower floors (`>=18`, `>= 20`, `>=12`, etc.; 174 of 266 locked packages declare an `engines.node` field). **No locked package requires Node 24+ exclusively**; the strictest *intersection* is satisfied by Node `20.19+`, `22.13+`, or `>=24`.

**Evidence-based CI recommendation (inference):** pin **Node.js 24** (matching local `v24.18.0` and the `>=24` branch of every strict engine constraint). Node 22.13+ or 20.19+ would also satisfy the locked engine ranges. Do not claim a project-mandated Node version — none is declared. npm 11.16.0 locally; lockfileVersion 3 requires npm 7+ (npm 9+ for v3 generation), so the runner's bundled npm for Node 24 satisfies it.

---

## 4. Lockfile assessment

**Verified facts (`D:\Codevanta\package-lock.json`, 3,646 lines):**

- Lockfile type: npm `package-lock.json`; `"lockfileVersion": 3`, `"requires": true` (`:4-5`); `"name": "CodeVanta-frontend"`, `"version": "0.0.0"` (`:2-3`) match `package.json:2,4`.
- Root package block (`:7-30`) declares the exact same 9 `dependencies` and 9 `devDependencies` with identical version ranges as `package.json:12-33` — **0 root mismatches** in either direction.
- **266** locked package entries under `packages` (excluding the `""` root); **117** marked `dev: true`, **47** marked `optional: true`.
- **260** entries include both `resolved` (registry URL) and `integrity` (SHA-512) fields. The **6** entries without them (`:1146-1152` region, under `@tailwindcss/oxide-wasm32-wasi/node_modules/`) all have `"inBundle": true` and `"optional": true` — bundled optional WASM sub-dependencies, not missing integrity for top-level installs.
- No `npm-shrinkwrap.json`, Yarn `yarn.lock`, pnpm `pnpm-lock.yaml`, root workspace config, or `.npmrc` exists. The `"workspaces": ["packages/*"]` key at `:1897-1899` belongs to the published `node_modules/eslint` package metadata, not a root workspace.
- Local `node_modules/` exists (176 top-level entries) and no `dist/` directory exists; both are gitignored (`.gitignore:12-13`).

**Package-manager and reproducibility implications:**

- **`npm ci` is suitable (inference grounded in lockfile facts):** exact root match, lockfileVersion 3, and complete resolved/integrity coverage for non-bundled packages satisfy `npm ci` requirements. It installs exact locked versions and fails fast on manifest/lock desync — preferable to `npm install` in CI.
- All direct dependency specs use caret ranges (`^`), so `npm install` could drift within semver ranges; `npm ci` prevents that. Transitive versions are fully pinned in the lockfile.
- Lockfile is npm-specific; a Yarn/pnpm CI job would need a different lockfile or `npm ci` explicitly.

---

## 5. Frontend test/tooling assessment

**Verified facts:**

- **Build/tooling:** Vite 8 (`vite.config.js:1-11`) loads `@vitejs/plugin-react` (`:3,8`) and `@tailwindcss/vite` (`:4,9`); Tailwind CSS v4 is imported at `src\index.css:1`; entry HTML `index.html:11` loads `/src/main.jsx`; React root at `src\main.jsx:1-7`.
- **Lint:** ESLint 10 flat config (`eslint.config.js:1-21`) uses `@eslint/js` recommended, `eslint-plugin-react-hooks` flat recommended, `eslint-plugin-react-refresh` Vite config, `globals.browser`, JSX parser option, and `globalIgnores(['dist'])` (`:8`). Target files `**/*.{js,jsx}` (`:10`) cover all 26 tracked JS/JSX files (root configs + `src\`); no Python files are matched.
- **TypeScript:** not present — no `typescript` package in manifest/lockfile, no `.ts`/`.tsx` files; `@types/react` / `@types/react-dom` are unused dev pins.
- **Testing frameworks:** **none exist.** No `vitest`, `jest`, `playwright`, `cypress`, or `@testing-library/*` package appears in `package.json` or `package-lock.json`; no `test` script in `package.json:6-11`; no test/spec files anywhere outside `Backend/tests/` (verified via `git ls-files`). No frontend test runner should be claimed.
- **Environment variables in frontend source:** exactly one — `import.meta.env.VITE_API_BASE_URL || "http://localhost:8000/api/v1"` at `src\services\api.js:5` (runtime/HTTP base URL with a localhost fallback, with `withCredentials: true` at `:6` and CSRF cookie header logic at `:14-31`). No `.env` or `.env.example` file is tracked; `.gitignore:27-29` ignores `.env` and `.env.*` except `.env.example`.

---

## 6. Recommended CI commands and environment

**Working directory:** repository root `D:\Codevanta` (where `package.json`, `package-lock.json`, `eslint.config.js`, `vite.config.js`, `index.html`, and `src\` live).

```text
# working directory: D:\Codevanta (repository root), Node.js 24
npm ci
npm run lint
npm run build
```

**Basis and environment requirements:**

1. `npm ci` installs the exact 266 locked packages with integrity checks and fails if `package.json` and `package-lock.json` diverge (§4). It does not modify `package-lock.json`.
2. `npm run lint` (`eslint .`, `package.json:9`) and `npm run build` (`vite build`, `package.json:8`) are the only meaningful frontend quality gates — there is no `test` script.
3. **Node.js 24** (e.g. local `v24.18.0`) satisfies every strict `engines.node` constraint in the lockfile (§3); npm bundled with Node 24 handles lockfileVersion 3.
4. **No secrets or environment variables are required for `lint` or `build`:** `VITE_API_BASE_URL` (`src\services\api.js:5`) is read by Vite during build as `import.meta.env`; it has a safe default and no `.env` file exists. Setting it in CI would bake the chosen API base URL into the production bundle — a deployment decision, not a build secret. Do not pass backend secrets or GitHub tokens to the frontend build.
5. `dist/` output is gitignored (`.gitignore:13`); no deploy step is defined.

---

## 7. Verified facts, reasonable inferences, and unresolved decisions

### Verified facts

- `D:\Codevanta\package.json:6-11` defines only 4 scripts (`dev`, `build`, `lint`, `preview`); 9 caret-ranged runtime dependencies (`:12-22`) and 9 caret-ranged devDependencies (`:23-33`); no `engines`, `volta`, `packageManager`, `test`, or `typecheck`.
- All 9 runtime dependencies are genuinely used in source/config; `@types/react` and `@types/react-dom` are unused because the frontend has no TypeScript source or `typescript` package.
- `package-lock.json` is npm lockfileVersion 3 (`:4`) with 266 locked packages, exact root range match (0 mismatches), and `resolved`+`integrity` for all 260 non-bundled packages; the 6 exceptions are `inBundle: true`, `optional: true` WASM sub-dependencies.
- No `.nvmrc`, `.node-version`, `.npmrc`, or Volta config exists; local toolchain is Node `v24.18.0` / npm `11.16.0`.
- Strictest locked `engines.node` constraint is `^20.19.0 || ^22.13.0 || >=24` (ESLint 10.16.0 at `:1936`, `@eslint/js` 10.0.1 at `:387`, and @eslint/* transitives); Vite 8.4.1 requires `^20.19.0 || >=22.12.0` (`:3514`).
- No frontend test framework, test files, or `test` script exist; the only frontend-source env var is `VITE_API_BASE_URL` with a localhost default (`src\services\api.js:5`).

### Reasonable inferences

- **Node.js 24 is the best evidence-based CI target** (local `v24.18.0` plus satisfaction of all locked engine ranges), with 22.13+ / 20.19+ as viable alternatives; this is inferred from dependency metadata and local tooling, not declared by the project.
- `npm ci` at the repository root is the correct, reproducible install step; `npm install` would risk semver drift.
- `npm run lint` + `npm run build` are the complete available frontend CI checks.

### Unresolved decisions

1. Should the project add an explicit Node.js pin (`engines.node`, `.nvmrc`, or CI `setup-node` version) and, if so, target 24 exclusively or allow 20.19+/22.13+?
2. Should unused `@types/react` / `@types/react-dom` devDependencies be removed, or are they placeholders for a planned TypeScript migration?
3. Should a frontend test framework (e.g. Vitest + React Testing Library) and `test` script be introduced?
4. Should `VITE_API_BASE_URL` be set in CI/build (for a deployed API URL) or left at the localhost default?
5. Should `npm run lint` scope be narrowed (e.g. `eslint src`) or kept as `eslint .` as future root files are added?

---

## 8. Final Git safety state (after audit)

- Current branch: `main`
- HEAD commit: `5b265340c5a126dc58e7118aaf02579001b24e8c`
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

Only `docs/engineering/pr-workflow/day-1-m5-frontend-dependencies-audit.md` was added. No packages were installed, no builds/tests were run, `package-lock.json` was only read, no source/config was modified, no secrets were inspected, and no Git state-changing operation was executed. The report is **not staged or committed**.
