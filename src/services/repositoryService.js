
import api from "./api";

// Fetch all GitHub installations connected to the current user.
export const getInstallations = async () => {
    const response = await api.get("/installations");

    if (!response.data.success) {
        throw new Error(
            response.data.message || "Unable to fetch GitHub installations."
        );
    }

    return response.data.data;
};

// Fetch repositories belonging to a specific installation.
export const getRepositories = async (installationId) => {
    const response = await api.get(
        `/installations/${installationId}/repositories`
    );

    if (!response.data.success) {
        throw new Error(
            response.data.message || "Unable to fetch repositories."
        );
    }

    return response.data.data;
};

// Synchronize repositories with GitHub.
export const syncRepositories = async (installationId) => {
    const response = await api.post(
        `/installations/${installationId}/repositories/sync`
    );

    if (!response.data.success) {
        throw new Error(
            response.data.message || "Repository synchronization failed."
        );
    }

    return response.data.data;
};
