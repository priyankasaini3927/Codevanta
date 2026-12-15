
import api from "./api";

// Redirect the user to GitHub OAuth login.
export const loginWithGitHub = () => {
    window.location.href = `${api.defaults.baseURL}/auth/github/login`;
};

// Retrieve the currently authenticated user.
export const getCurrentUser = async () => {
    const response = await api.get("/auth/me");

    if (!response.data.success) {
        throw new Error(response.data.message || "Unable to fetch user.");
    }

    return response.data.data;
};

// Log out the currently authenticated user.
export const logout = async () => {
    const response = await api.post("/auth/logout");

    if (!response.data.success) {
        throw new Error(response.data.message || "Logout failed.");
    }

    return response.data;
};
