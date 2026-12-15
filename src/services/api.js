
import axios from "axios";

const api = axios.create({
    baseURL: import.meta.env.VITE_API_BASE_URL || "http://localhost:8000/api/v1",
    withCredentials: true,
    headers: {
        "Content-Type": "application/json",
    },
});

// Attach CSRF token to requests that modify data.

api.interceptors.request.use((config) => {
    const csrfCookie = document.cookie
        .split("; ")
        .find((cookie) => cookie.startsWith("codevanta_csrf="));

    const csrfToken = csrfCookie
        ? decodeURIComponent(csrfCookie.slice("codevanta_csrf=".length))
        : null;

    if (
        csrfToken &&
        ["post", "put", "patch", "delete"].includes(config.method?.toLowerCase())
    ) {
        config.headers["X-CSRF-Token"] = csrfToken;
    }

    return config;
});

export default api;
