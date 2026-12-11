# Browser authentication and CSRF integration

## Login and session cookies

Start login with a top-level browser navigation to `GET /api/v1/auth/github/login`. After GitHub returns to the configured callback, the API redirects to the frontend and sets two cookies:

- `codevanta_session`: the authentication cookie. It is `HttpOnly`; frontend JavaScript must not read it.
- `codevanta_csrf`: the CSRF token cookie. It is JavaScript-readable; copy its value into the `X-CSRF-Token` request header for unsafe API requests. The token is HMAC-authenticated and bound to the current session; the session cookie itself remains `HttpOnly`.

The cookie names can be changed with `SESSION_COOKIE_NAME` and `CSRF_COOKIE_NAME`.

## Sending authenticated requests

Send cookies with requests (`credentials: "include"` in Fetch, or `withCredentials: true` in Axios). For every cookie-authenticated request that changes state (`POST`, `PUT`, `PATCH`, or `DELETE`), read the CSRF cookie immediately before sending and set `X-CSRF-Token` to the exact same value. The API verifies the token's HMAC signature against the raw session cookie without exposing that session cookie to JavaScript. This includes `POST /api/v1/auth/logout` and applies to future unsafe API endpoints automatically when the session cookie is present.

Example:

```js
function readCookie(name) {
  const prefix = `${encodeURIComponent(name)}=`;
  const item = document.cookie
    .split(";")
    .map((part) => part.trim())
    .find((part) => part.startsWith(prefix));
  return item ? decodeURIComponent(item.slice(prefix.length)) : null;
}

const csrfToken = readCookie("codevanta_csrf");
const response = await fetch(`${API_URL}/api/v1/auth/logout`, {
  method: "POST",
  credentials: "include",
  headers: {
    "Content-Type": "application/json",
    "X-CSRF-Token": csrfToken ?? "",
  },
});
```

The CSRF value contains a fresh random nonce and an HMAC signature over that nonce plus the current raw session token. The HMAC signing key is domain-separated from the existing Fernet key; CSRF values and raw session tokens are not stored in the database. A fresh token is generated whenever login creates a new session. The API compares the cookie and header in constant time, then verifies signature and session binding in constant time. It also rejects unsafe cookie-authenticated requests whose `Origin` or `Referer` does not match an explicitly configured `CORS_ORIGINS` entry. Browsers set these headers automatically; frontend code should not attempt to set them manually. If neither header is present, the signed, session-bound token is still required.

A missing, malformed, mismatched, invalidly signed, or session-mismatched token, or an untrusted `Origin`/`Referer`, returns HTTP 403 with error code `csrf_validation_failed`. Re-read the CSRF cookie after login or any session rotation; logout clears both cookies with their original path, SameSite, Secure, and HttpOnly settings.

## Deployment configuration

Set `CORS_ORIGINS` to exact frontend origins only (scheme, host, and optional port), either as a JSON list or comma-separated values. Wildcards, credentials in URLs, paths, invalid ports, and malformed origins are rejected. Credentialed CORS is enabled and explicitly allows `X-CSRF-Token`.

For a cross-site frontend/API deployment, use HTTPS, `SESSION_COOKIE_SAMESITE=none`, and secure cookies. Production forces the session and CSRF cookies to use `Secure`; `SameSite=None` is rejected unless secure cookies are active. Keep the session cookie `HttpOnly` and never copy its value into JavaScript or request headers.
