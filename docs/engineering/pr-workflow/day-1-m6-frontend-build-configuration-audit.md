# Codevanta Day 1 — M6: Frontend Build Configuration Audit

**Repository:** `D:\Codevanta`
**Audit type:** strictly read-only static source inspection; only this single report is created
**Scope:** how the root frontend is built for production, Vite/plugin/CSS/asset/env configuration, and what GitHub Actions CI must validate

---

## 1. Audit scope and method

### Git safety baseline (before audit)

- Current branch: `main`
- HEAD commit: `e2c569d4bbeda65fba93ed137f202a1b21d1831d`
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

All 10 pre-existing untracked review artifacts and the M1–M5 reports are preserved.

### Method (static inspection only)

- Read all build-relevant tracked files in full (`vite.config.js`, `index.html`, `package.json`, `src\main.jsx`, `src\App.jsx`, `src\services\api.js`, `src\services\authService.js`, `.gitignore`, `README.md`).
- Parsed `package-lock.json` read-only only where it explains build plugins/native bindings (not a repeat of M5's dependency/version audit).
- Enumerated tracked files with `git ls-files`; searched tracked frontend sources with `git grep`/`Select-String` for CSS imports, asset references, relative import resolution, absolute SPA paths, and environment variables.
- **Commands actually executed are read-only:** Git status/ls-files/grep, file reads, JSON parsing, `Get-ChildItem` existence/size checks, relative-import resolution check.
- **Not executed:** `npm ci`, `npm install`, `npm run build`, `npm run lint`, `npm run dev`, `npm run preview`, no Vite/ESLint invocation, no deployment or server. **No production build was run or verified** (see §12).

---

## 2. Files inspected

| Path | Role / lines |
|---|---|
| `D:\Codevanta\vite.config.js` | Entire Vite config — 11 lines (`:1-11`) |
| `D:\Codevanta\index.html` | Vite HTML entry — 13 lines (`:1-13`) |
| `D:\Codevanta\package.json` | Scripts `dev`/`build`/`lint`/`preview` (`:6-11`); direct deps (`:12-33`) |
| `D:\Codevanta\package-lock.json` | Consulted only for build plugin/native-binding relationships (3,646 lines) |
| `D:\Codevanta\eslint.config.js` | Flat ESLint config — 21 lines; `globalIgnores(['dist'])` (`:8`) |
| `D:\Codevanta\src\main.jsx` | JS entry — 7 lines (`:1-7`) |
| `D:\Codevanta\src\App.jsx` | Router/root component — 39 lines (`:1-39`) |
| `D:\Codevanta\src\index.css` | Only imported CSS entry — 594 lines; `@import "tailwindcss";` at `:1` |
| `D:\Codevanta\src\App.css` | 184 lines; **not imported anywhere** |
| `D:\Codevanta\src\services\api.js` | Axios instance with `import.meta.env.VITE_API_BASE_URL` (`:5`), CSRF interceptor (`:14-31`) |
| `D:\Codevanta\src\services\authService.js` | GitHub OAuth redirect using `api.defaults.baseURL` (`:6`) |
| `D:\Codevanta\src\pages\Landing.jsx` | Hard-coded `<a href="/login">` links (`:524`, `:558`) |
| `D:\Codevanta\public\favicon.svg`, `public\icons.svg` | Public assets — 9,522 bytes and 5,055 bytes |
| `D:\Codevanta\src\assets\hero.png`, `react.svg`, `vite.svg` | Source assets — 13,057 / 4,126 / 8,710 bytes; **all unreferenced** |
| `D:\Codevanta\.gitignore` | `node_modules/` (`:12`), `dist/` (`:13`), `dist-ssr/` (`:14`), `*.local` (`:15`), `.env` rules (`:27-29`) |
| `D:\Codevanta\README.md` | `# Codevanta` only (`:1`); no build/deploy documentation |

Tracked frontend source: 25 `.js`/`.jsx` files under `src/` plus `vite.config.js` and `eslint.config.js` (27 total); `index.html`; 2 `public/` assets; 3 `src/assets/` files; 2 CSS files.

---

## 3. Actual build pipeline (static trace from entry point to output)

1. **Command:** `npm run build` → `vite build` (`package.json:8`); `npm run dev` → `vite` (`:7`); `npm run preview` → `vite preview` (`:10`). No other build-related script exists.
2. **Config load:** Vite loads `D:\Codevanta\vite.config.js:6-11` from the repo root (ESM because `package.json:5` declares `"type": "module"`). It registers only two plugins: `react()` (`:8`, from `@vitejs/plugin-react`) and `tailwindcss()` (`:9`, from `@tailwindcss/vite`).
3. **HTML entry:** `D:\Codevanta\index.html:11` loads `<script type="module" src="/src/main.jsx">`; `:5` references `/favicon.svg`; `:7` sets `<title>CodeVanta-frontend</title>`. No `<meta base>`, no inline scripts, no external CDN links.
4. **JS entry:** `D:\Codevanta\src\main.jsx:1-4` imports `React`, `ReactDOM` (`react-dom/client`), `./App.jsx`, and `./index.css`; `:6-8` mounts `<React.StrictMode><App /></React.StrictMode>` into `#root` (`index.html:9`).
5. **App graph:** `src\App.jsx:2` imports `BrowserRouter, Routes, Route` from `react-router-dom`; `:4-15` statically imports 10 pages and `GlassTransition`; `:19-35` defines 10 client-side routes (`/`, `/login`, `/signup`, `/dashboard`, `/repositories`, `/issues`, `/code-review`, `/pull-requests`, `/reports`, `/settings`). No `React.lazy`, dynamic `import()`, or code-splitting boundaries were found in tracked source.
6. **CSS graph:** `src\index.css:1` imports Tailwind CSS v4; the remaining 593 lines are custom CSS (glass transition animations, layout rules). No other CSS file is imported; `src\App.css` is dead/unreferenced.
7. **Env substitution:** Vite replaces `import.meta.env.VITE_API_BASE_URL` at `src\services\api.js:5` during transform/bundling (only occurrence in tracked frontend source; §8).
8. **Bundling and output (defaults, not explicitly configured):** because `vite.config.js` contains no `build`, `base`, `resolve`, or `server` keys, Vite's built-in defaults govern bundling, output directory, asset hashing/inlining, minification, and source maps (§6, §9). No emitted files were inspected because no build was executed.

**Static import-resolution check:** all 27 relative/`/`-prefixed source imports resolve to tracked files on a case-sensitive filesystem (e.g. `./App.jsx`, `./index.css`, `./pages/Landing`, `/favicon.svg`, `/src/main.jsx`). The only two `/`-prefixed non-file strings are SPA links `<a href="/login">` at `src\pages\Landing.jsx:524,558`. No case-mismatch was detected in tracked imports.

---

## 4. Vite and plugin configuration

**Explicitly configured (`D:\Codevanta\vite.config.js:1-11`):**

```js
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

export default defineConfig({
  plugins: [
    react(),
    tailwindcss(),
  ],
})
```

| Setting | Status | Evidence |
|---|---|---|
| `plugins` | **Explicitly configured:** `@vitejs/plugin-react` + `@tailwindcss/vite`, default options | `vite.config.js:2-4,6-10` |
| `base` | **Not configured** — Vite default `/` applies | `vite.config.js:6-11` |
| `resolve.alias` | **Not configured** — relative imports only | `vite.config.js:6-11`; import scan in §3 |
| `build.outDir` | **Not configured** — Vite default `dist` applies | `vite.config.js:6-11`; `.gitignore:13` ignores `dist/` |
| `build.sourcemap` | **Not configured** — Vite default (off) applies | `vite.config.js:6-11` |
| `build.minify`, `build.rollupOptions`/chunking, `build.assetsInlineLimit`, `build.assetsDir` | **Not configured** — Vite/Rolldown defaults apply | `vite.config.js:6-11`; `package-lock.json:3498-3506` (`vite@8.4.1` depends on `rolldown@~1.3.4`) |
| `server`, `preview`, `define`, `css`, `publicDir` | **Not configured** — Vite defaults apply | `vite.config.js:6-11` |

**Plugin roles (source/lockfile evidence):**
- `@vitejs/plugin-react@6.3.1` (`package-lock.json:1337-1346`) provides React JSX/Fast Refresh transformation; used default options.
- `@tailwindcss/vite@4.3.5` (`package-lock.json:1213-1220`) integrates Tailwind v4 through `@tailwindcss/node`, `@tailwindcss/oxide`, and `tailwindcss` (`:1216-1220`); used default options.

**Native binding implication for Linux CI:** `@tailwindcss/oxide` (`package-lock.json` optional deps) and `rolldown@1.3.4` / `lightningcss@1.33.0` ship platform-specific optional packages including `*-linux-x64-gnu` and `*-linux-x64-musl`. `package-lock.json` includes Linux bindings, so `npm ci` on `ubuntu-latest` resolves the correct native binaries; this was inspected statically, not executed.

---

## 5. CSS / Tailwind CSS v4 integration

- **Single CSS entry:** `src\index.css:1` — `@import "tailwindcss";` (Tailwind v4 CSS-first entry; no `tailwind.config.js`, `postcss.config.js`, `@config`, `@theme`, `@plugin`, or `@source` directives exist in tracked files).
- **Custom CSS:** 593 additional lines in `src\index.css` (`:3-594`), including `.glass-transition-overlay` (`:16-23`) and `.glass-impact-flash` (`:25-39`) animations; no `url(...)` or `@font-face` references, so no additional CSS asset fetches.
- **Utility usage:** 917 `className=` attributes across 25 `src\` JS/JSX files and 554 bracketed arbitrary-value tokens (e.g. `shadow-[0_0_25px_rgba(124,58,237,.55)]` at `src\pages\Landing.jsx:525`), which Tailwind v4's Oxide scanner must discover via Vite's content detection. No explicit `@source` paths are configured; default Vite-plugin scanning applies.
- **`src\App.css` (184 lines) is dead code:** zero references in tracked files (`git grep -F App.css` → 0 matches); it is not bundled into the production CSS output.

---

## 6. Asset handling

| Asset | Location | Referenced? | Pipeline behavior |
|---|---|---|---|
| `favicon.svg` (9,522 bytes) | `public\favicon.svg` | **Yes** — `index.html:5` `<link rel="icon" href="/favicon.svg">` | Copied verbatim to `dist/favicon.svg` by Vite's default `publicDir` handling and served at root `/favicon.svg` |
| `icons.svg` (5,055 bytes) | `public\icons.svg` | **No** (`git grep` → 0 matches) | Still copied to `dist/icons.svg` by default `publicDir` behavior |
| `hero.png`, `react.svg`, `vite.svg` | `src\assets\` (13,057 / 4,126 / 8,710 bytes) | **No** (0 matches across tracked source) | Not bundled; no emitted hashed asset for them |
| JS/CSS bundles | generated | — | Default Vite hashing/inlining under `dist/assets/` (unverified — no build run) |

**Path and case-sensitivity findings:** all tracked imports resolve with exact casing on case-sensitive filesystems (§3). Absolute URLs are limited to `/favicon.svg`, `/src/main.jsx`, and SPA route links `/login` (`src\pages\Landing.jsx:524,558`) — no Windows-specific drive paths, backslashes, or mixed-case file collisions were found in tracked source. `index.html:5` uses a root-absolute asset URL, so hosting under a non-root path would require `base` configuration (currently absent).

---

## 7. Environment-variable behavior

- **Only one environment variable appears in tracked frontend source:** `import.meta.env.VITE_API_BASE_URL` at `src\services\api.js:5`, with fallback `"http://localhost:8000/api/v1"`.
  - `api = axios.create({ baseURL: ..., withCredentials: true, headers: { "Content-Type": "application/json" } })` (`:4-10`).
  - CSRF interceptor reads `codevanta_csrf` cookie and sets `X-CSRF-Token` for `post`/`put`/`patch`/`delete` (`:14-31`).
  - `src\services\authService.js:6` builds the GitHub OAuth redirect as `` `${api.defaults.baseURL}/auth/github/login` `` — so the baked-in base URL affects both API calls and OAuth navigation at runtime.
- **Build-time substitution, not runtime config:** Vite statically replaces `import.meta.env.VITE_*` during `vite build`. With `VITE_API_BASE_URL` unset (no `.env` / `.env.example` tracked; `.gitignore:27-29` ignores env files), the production bundle embeds `http://localhost:8000/api/v1`. Building without the variable **does not fail**, but a deployed Static build would target localhost.
- **No secrets:** no `VITE_` secret, token, or backend credential appears in tracked frontend source; `.env` values were not inspected or printed. Do not pass backend secrets into a frontend build (any `VITE_*` value is embedded in client JS).

---

## 8. Production output

- **Output directory:** Vite's default `dist/` at `D:\Codevanta\dist` (not explicitly set in `vite.config.js`). Currently **absent** on disk (verified via `Test-Path`).
- **Git ignore status:** `dist/` is ignored by `.gitignore:13` (also `dist-ssr/` at `:14`, `*.local` at `:15`); ESLint explicitly ignores `dist` (`eslint.config.js:8`). No tracked build artifacts exist.
- **Expected contents (default Vite behavior, inference — not verified):** `index.html`, `favicon.svg`, `icons.svg`, and hashed JS/CSS bundles under `dist/assets/`. Exact filenames, chunk count, sizes, and source maps were not measured because no build was run.

---

## 9. CI implications

**Clean CI build suitability (`npm ci` → `npm run build`, repo root `D:\Codevanta`, Node.js 24 per M5):** no blocking static issue was found. All relative imports resolve with exact case, no missing local asset references exist, no environment variable or secret is required for `vite build` to succeed, `public/` assets exist, and the lockfile contains Linux native bindings for Tailwind Oxide/Rolldown/Lightning CSS. **However, a successful `npm ci` + `npm run build` on Linux CI is an inference, not a verified result** (§12).

**What CI must validate / consider:**

1. **Working directory:** repository root `D:\Codevanta` — `package.json`, `vite.config.js`, `index.html`, `public/`, and `src/` all live at root (consistent with M2/M5).
2. **Install:** `npm ci` (lockfileVersion 3, exact root match per M5) — preferable to `npm install` for reproducibility.
3. **Quality gates:** `npm run lint` (`eslint .`) and `npm run build` (`vite build`); no `test` script exists (M5).
4. **SPA routing fallback:** `src\App.jsx:19` uses `BrowserRouter` with 10 client-side routes (`:23-33`) and `src\pages\Landing.jsx:524,558` uses full-page `<a href="/login">` links. A static host serving `dist/` **must rewrite unknown paths to `index.html`** (or client-side deep links/refresh return 404). No SPA fallback config exists in this repo (no `_redirects`, `vercel.json`, `nginx.conf`, `web.config`, Dockerfile, or workflow). This is a **deployment requirement, not a build failure**.
5. **Root-absolute `base`:** with `base` unset, `index.html:5` (`/favicon.svg`) and `/assets/...` bundles assume hosting at a domain root; subpath hosting would need `base` configured.
6. **Linux vs Windows:** local development appears Windows (`D:\Codevanta`), while GitHub Actions `ubuntu-latest` uses Linux; case-sensitive import resolution passed statically, and Linux native optional deps are present in `package-lock.json`. First CI build should confirm native binding selection.
7. **Output artifact:** `dist/` is gitignored; if a later workflow uploads/deploys it, that decision must be made explicitly (currently no deploy config exists).

---

## 10. Risks and recommendations

**Risks (verified facts unless noted):**

- **No build executed:** success of `npm ci` + `npm run build` on Node 24 / Linux is unverified; Vite 8 + Rolldown + Tailwind v4 Oxide native bindings could surface runtime-only issues.
- **No explicit Node pin / `engines`:** `package.json` has no `engines` (M5); CI must choose a Node version explicitly (M5 recommends Node 24 based on locked engines).
- **Baked-in localhost API URL:** unset `VITE_API_BASE_URL` embeds `http://localhost:8000/api/v1` (`src\services\api.js:5`) in the production bundle, affecting Axios calls and OAuth redirect (`src\services\authService.js:6`).
- **No SPA fallback / deployment config:** deep-link refresh and `<a href="/login">` (`Landing.jsx:524,558`) require host-level rewrite to `index.html`, currently unspecified.
- **Dead code/assets shipped or retained:** `src\App.css` (184 lines) is unreferenced; `public\icons.svg` (5,055 bytes) is copied to `dist/` despite zero references; `src\assets\hero.png`, `react.svg`, `vite.svg` are unreferenced.
- **No source-map/chunking/minification policy:** all build splits, sourcemaps, and minification are Vite defaults; no explicit configuration to audit or pin.
- **No build-specific scripts beyond `vite build`:** no typecheck, env validation, or artifact verification step.

**Recommendations (no files changed):**

1. Add a CI job at repo root on Node 24 running `npm ci`, `npm run lint`, and `npm run build` (and upload/verify `dist/` only if deployment is desired).
2. Decide whether CI/deploy must set `VITE_API_BASE_URL` (build-time value) and document that it is public client configuration, not a secret.
3. Decide the hosting target and SPA fallback policy (`index.html` rewrite) plus `base` if hosted on a subpath.
4. Optionally remove dead `src\App.css` and unreferenced `public\icons.svg` / `src\assets\*` in a separate cleanup task.
5. If deterministic output/sourcemaps/chunk budgets matter, add explicit `build` settings in `vite.config.js` in a separate implementation task.

---

## 11. Explicit verification status

| Check | Status | Basis |
|---|---|---|
| Git baseline and preserved untracked artifacts | **Verified** | `git status --short --branch`, `git rev-parse HEAD` |
| Exact Vite/plugin config | **Verified** | `vite.config.js:1-11` read in full |
| Entry point → module graph → CSS graph | **Verified statically** | `index.html`, `src\main.jsx`, `src\App.jsx`, `src\index.css`, relative-import resolution check |
| Env-variable usage | **Verified statically** | `git grep` across tracked frontend source: only `src\services\api.js:5` |
| Asset references and case sensitivity | **Verified statically** | `git grep`, `git ls-files`, import-resolution check |
| `dist/` gitignore status and current absence | **Verified** | `.gitignore:13`, `Test-Path dist` |
| Native Linux bindings present in lockfile | **Verified statically** | `package-lock.json` optionalDependencies for `@tailwindcss/oxide`, `rolldown`, `lightningcss` |
| `npm ci` succeeds on Node 24 / Linux | **NOT executed / unverified** | No install run |
| `npm run build` succeeds; output filenames, chunk sizes, sourcemaps, minification | **NOT executed / unverified** | No build run |
| `npm run lint` succeeds | **NOT executed / unverified** | No lint run (M6 scope) |
| Deployed SPA fallback behavior | **NOT applicable / no deployment config** | No host config in repo |

---

## 12. Final audit verdict

**Verdict: static configuration is clean and structurally supports a CI build of `npm ci` followed by `npm run build` from the repository root; no blocking static defects were found.** The Vite config is minimal (two plugins, all other behavior default), all source imports resolve with exact casing, only one optional build-time env var exists (`VITE_API_BASE_URL`, safe localhost default), `dist/` is gitignored, and Linux native bindings are locked.

**Caveats:** the build itself was **not run**, so success on Linux/Node 24 is unverified; production runtime decisions remain open for `VITE_API_BASE_URL`, SPA host fallback to `index.html`, and root vs subpath `base`. Dead CSS/asset files are cosmetic risks, not build blockers.

---

## 13. Final Git safety state (after audit)

- Current branch: `main`
- HEAD commit: `e2c569d4bbeda65fba93ed137f202a1b21d1831d`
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

Only `docs/engineering/pr-workflow/day-1-m6-frontend-build-configuration-audit.md` was added (shown as `?? docs/` by Git). All 10 pre-existing untracked review artifacts are untouched; no application/config/package/lockfile was modified; no install, build, lint, migration, database access, branch, commit, push, stash, reset, or clean was executed.
