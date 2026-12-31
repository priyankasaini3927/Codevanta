
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
    Search,
    FolderGit2,
    GitBranch,
    Clock,
    ArrowUpRight,
    ShieldCheck,
    AlertTriangle,
    Sparkles,
    X,
    Code2,
    RefreshCw,
    ExternalLink,
    Layers,
} from "lucide-react";
import { FaGithub } from "react-icons/fa";
import AppLayout from "../components/AppLayout";
import {
    getInstallations,
    getRepositories,
    syncRepositories,
} from "../services/repositoryService";

const statusStyles = {
    Active: "border-emerald-400/30 bg-emerald-500/10 text-emerald-300",
    Inactive: "border-rose-400/30 bg-rose-500/10 text-rose-300",
};

function formatDate(date) {
    if (!date) return "Not analyzed yet";

    const parsedDate = new Date(date);

    if (Number.isNaN(parsedDate.getTime())) {
        return "Not available";
    }

    return parsedDate.toLocaleString(undefined, {
        dateStyle: "medium",
        timeStyle: "short",
    });
}

function getErrorMessage(error) {
    return (
        error.response?.data?.message ||
        error.message ||
        "Something went wrong. Please try again."
    );
}

function RepositoryCard({ repo, onClick }) {
    const isActive = repo.is_active;
    const status = isActive ? "Active" : "Inactive";

    return (
        <button
            type="button"
            onClick={onClick}
            className="group w-full cursor-pointer rounded-2xl border border-violet-400/20 bg-gradient-to-br from-[#100d32]/95 to-[#08071f]/95 p-6 text-left shadow-[inset_0_0_24px_rgba(79,70,229,0.08)] transition duration-300 hover:-translate-y-1 hover:border-violet-400/50 hover:shadow-[0_0_24px_rgba(109,40,217,0.18)]"
        >
            <div className="flex items-start justify-between gap-3">
                <div className="flex min-w-0 items-center gap-4">
                    <div className="grid h-12 w-12 shrink-0 place-items-center rounded-xl border border-violet-400/20 bg-violet-600/15">
                        <FaGithub className="h-7 w-7 text-violet-300" />
                    </div>

                    <div className="min-w-0">
                        <h3 className="truncate text-lg font-bold">
                            {repo.name}
                        </h3>
                        <p className="mt-1 truncate text-xs text-indigo-300">
                            {repo.full_name}
                        </p>
                    </div>
                </div>

                <ArrowUpRight className="h-5 w-5 shrink-0 text-indigo-400 transition group-hover:text-violet-300" />
            </div>

            <div className="mt-6">
                <span
                    className={`inline-flex items-center gap-2 rounded-full border px-3 py-1.5 text-xs font-semibold ${statusStyles[status]}`}
                >
                    {isActive ? (
                        <ShieldCheck className="h-3.5 w-3.5" />
                    ) : (
                        <AlertTriangle className="h-3.5 w-3.5" />
                    )}
                    {status}
                </span>
            </div>

            <div className="mt-6 grid grid-cols-2 gap-4 border-t border-indigo-400/10 pt-5">
                <div>
                    <p className="text-xs text-indigo-400">Language</p>
                    <p className="mt-2 text-sm font-medium">
                        {repo.language || "Not specified"}
                    </p>
                </div>

                <div>
                    <p className="text-xs text-indigo-400">Default branch</p>
                    <p className="mt-2 flex items-center gap-2 text-sm font-medium">
                        <GitBranch className="h-4 w-4 shrink-0 text-violet-400" />
                        <span className="truncate">
                            {repo.default_branch || "Not available"}
                        </span>
                    </p>
                </div>

                <div className="col-span-2">
                    <p className="text-xs text-indigo-400">Last analyzed</p>
                    <p className="mt-2 flex items-center gap-2 text-xs font-medium">
                        <Clock className="h-4 w-4 shrink-0 text-blue-400" />
                        {formatDate(repo.last_analyzed_at)}
                    </p>
                </div>
            </div>

            <p className="mt-5 border-t border-indigo-400/10 pt-4 text-xs font-medium text-violet-300 opacity-80 group-hover:opacity-100">
                View repository details <span className="ml-1">→</span>
            </p>
        </button>
    );
}

function RepositoryDetails({ repo, onClose }) {
    if (!repo) return null;

    const isActive = repo.is_active;
    const status = isActive ? "Active" : "Inactive";

    return (
        <div
            className="fixed inset-0 z-[100] flex items-center justify-center bg-black/70 p-4 backdrop-blur-sm"
            onClick={onClose}
        >
            <div
                role="dialog"
                aria-modal="true"
                aria-labelledby="repository-modal-title"
                onClick={(e) => e.stopPropagation()}
                className="w-full max-w-xl rounded-2xl border border-violet-400/30 bg-gradient-to-br from-[#151039] to-[#08071f] p-6 shadow-[0_0_50px_rgba(109,40,217,0.2)] sm:p-8"
            >
                <div className="flex items-start justify-between gap-4">
                    <div className="flex min-w-0 items-center gap-4">
                        <div className="grid h-14 w-14 shrink-0 place-items-center rounded-xl border border-violet-400/20 bg-violet-600/15">
                            <FaGithub className="h-8 w-8 text-violet-300" />
                        </div>

                        <div className="min-w-0">
                            <h2
                                id="repository-modal-title"
                                className="truncate text-2xl font-bold"
                            >
                                {repo.name}
                            </h2>
                            <p className="mt-1 truncate text-sm text-indigo-300">
                                {repo.full_name}
                            </p>
                        </div>
                    </div>

                    <button
                        onClick={onClose}
                        aria-label="Close repository details"
                        className="rounded-lg border border-violet-400/20 p-2 text-indigo-300 transition hover:bg-violet-500/20 hover:text-white"
                    >
                        <X size={20} />
                    </button>
                </div>

                <div className="mt-6">
                    <span
                        className={`inline-flex items-center gap-2 rounded-full border px-3 py-2 text-xs font-semibold ${statusStyles[status]}`}
                    >
                        {isActive ? (
                            <ShieldCheck size={15} />
                        ) : (
                            <AlertTriangle size={15} />
                        )}
                        {status}
                    </span>
                </div>

                <div className="mt-7 grid grid-cols-2 gap-4">
                    <div className="rounded-xl border border-violet-400/15 bg-[#0c0a29] p-4">
                        <Code2 className="mb-3 text-violet-400" size={21} />
                        <p className="text-xs text-indigo-300">
                            Primary language
                        </p>
                        <p className="mt-1 font-semibold">
                            {repo.language || "Not specified"}
                        </p>
                    </div>

                    <div className="rounded-xl border border-violet-400/15 bg-[#0c0a29] p-4">
                        <GitBranch className="mb-3 text-violet-400" size={21} />
                        <p className="text-xs text-indigo-300">
                            Default branch
                        </p>
                        <p className="mt-1 break-all font-semibold">
                            {repo.default_branch || "Not available"}
                        </p>
                    </div>

                    <div className="col-span-2 rounded-xl border border-violet-400/15 bg-[#0c0a29] p-4">
                        <Clock className="mb-3 text-blue-400" size={21} />
                        <p className="text-xs text-indigo-300">
                            Last analyzed
                        </p>
                        <p className="mt-1 text-sm font-semibold">
                            {formatDate(repo.last_analyzed_at)}
                        </p>
                    </div>
                </div>

                <div className="mt-6 rounded-xl border border-indigo-400/15 bg-[#0c0a29]/70 p-4">
                    <p className="text-xs font-semibold text-indigo-300">
                        Repository information
                    </p>
                    <p className="mt-2 break-all text-sm text-gray-300">
                        {repo.full_name}
                    </p>
                    <p className="mt-2 text-xs text-gray-400">
                        GitHub repository ID: {repo.github_repo_id}
                    </p>
                </div>

                <a
                    href={repo.repo_url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="mt-6 flex w-full items-center justify-center gap-2 rounded-xl bg-gradient-to-r from-[#6a00ff] to-[#0a7cff] px-5 py-3 text-sm font-semibold text-white shadow-[0_0_20px_rgba(79,70,229,0.25)] transition hover:opacity-90"
                >
                    <ExternalLink size={17} />
                    Open on GitHub
                </a>
            </div>
        </div>
    );
}

export default function Repositories() {
    const [installations, setInstallations] = useState([]);
    const [selectedInstallation, setSelectedInstallation] = useState("");
    const [repositories, setRepositories] = useState([]);

    const [search, setSearch] = useState("");
    const [filter, setFilter] = useState("All");
    const [selectedRepo, setSelectedRepo] = useState(null);

    const [loadingInstallations, setLoadingInstallations] = useState(true);
    const [loadingRepositories, setLoadingRepositories] = useState(false);
    const [syncing, setSyncing] = useState(false);

    const [error, setError] = useState("");
    const [syncMessage, setSyncMessage] = useState("");

    const repoRequestIdRef = useRef(0);
    const selectedInstallationRef = useRef(selectedInstallation);
    const isMountedRef = useRef(true);

    useEffect(() => {
        isMountedRef.current = true;

        return () => {
            isMountedRef.current = false;
            repoRequestIdRef.current += 1;
        };
    }, []);

    const nextRepositoryRequestId = useCallback(() => {
        repoRequestIdRef.current += 1;
        return repoRequestIdRef.current;
    }, []);

    // Load connected GitHub installations.
    useEffect(() => {
        let cancelled = false;

        const loadInstallations = async () => {
            setLoadingInstallations(true);
            setError("");

            try {
                const data = await getInstallations();

                if (cancelled) return;

                const installationList = Array.isArray(data) ? data : [];
                setInstallations(installationList);

                if (installationList.length > 0) {
                    const initialInstallationId = String(
                        installationList[0].installation_id
                    );
                    selectedInstallationRef.current = initialInstallationId;
                    setSelectedInstallation(initialInstallationId);
                }
            } catch (err) {
                if (!cancelled) {
                    setError(getErrorMessage(err));
                }
            } finally {
                if (!cancelled) {
                    setLoadingInstallations(false);
                }
            }
        };

        loadInstallations();

        return () => {
            cancelled = true;
        };
    }, []);

    // Shared repository fetch: data/validation/error mapping only; state updates come from caller callbacks.
    const loadRepositories = useCallback(async ({
        installationId,
        requestId,
        onStart,
        onSuccess,
        onError,
        onSettled,
    }) => {
        const isCurrent = () =>
            isMountedRef.current &&
            repoRequestIdRef.current === requestId &&
            selectedInstallationRef.current === installationId;

        if (!installationId) {
            if (isCurrent()) {
                onSuccess([]);
            }
            return;
        }

        if (isCurrent()) {
            onStart();
        }

        try {
            const data = await getRepositories(installationId);
            if (isCurrent()) {
                onSuccess(Array.isArray(data) ? data : []);
            }
        } catch (err) {
            if (isCurrent()) {
                onError(getErrorMessage(err));
            }
        } finally {
            if (isCurrent()) {
                onSettled();
            }
        }
    }, []);

    const userRepositoryCallbacks = useMemo(
        () => ({
            onStart: () => {
                setLoadingRepositories(true);
                setError("");
            },
            onSuccess: (data) => setRepositories(data),
            onError: (message) => {
                setRepositories([]);
                setError(message);
            },
            onSettled: () => setLoadingRepositories(false),
        }),
        []
    );

    useEffect(() => {
        if (!selectedInstallation) return;

        const requestId = nextRepositoryRequestId();
        loadRepositories({
            installationId: selectedInstallation,
            requestId,
            ...userRepositoryCallbacks,
        });

        return () => {
            if (repoRequestIdRef.current === requestId) {
                repoRequestIdRef.current += 1;
            }
        };
    }, [
        selectedInstallation,
        loadRepositories,
        nextRepositoryRequestId,
        userRepositoryCallbacks,
    ]);

    // Synchronize repositories with GitHub.
    const handleSync = async () => {
        if (!selectedInstallation || syncing) return;

        const syncInstallationId = selectedInstallation;
        setSyncing(true);
        setError("");
        setSyncMessage("");

        try {
            const summary = await syncRepositories(syncInstallationId);

            if (
                !isMountedRef.current ||
                selectedInstallationRef.current !== syncInstallationId
            ) {
                return;
            }

            setSyncMessage(
                `Sync complete! Fetched: ${summary.fetched}, Created: ${summary.created}, Updated: ${summary.updated}, Deactivated: ${summary.deactivated}.`
            );

            const requestId = nextRepositoryRequestId();
            await loadRepositories({
                installationId: syncInstallationId,
                requestId,
                ...userRepositoryCallbacks,
            });
        } catch (err) {
            if (
                isMountedRef.current &&
                selectedInstallationRef.current === syncInstallationId
            ) {
                setError(getErrorMessage(err));
            }
        } finally {
            if (isMountedRef.current) {
                setSyncing(false);
            }
        }
    };

    const filteredRepositories = useMemo(() => {
        return repositories.filter((repo) => {
            const searchText = search.toLowerCase();

            const matchesSearch = [
                repo.name,
                repo.full_name,
                repo.language,
                repo.default_branch,
            ]
                .filter(Boolean)
                .join(" ")
                .toLowerCase()
                .includes(searchText);

            const matchesFilter =
                filter === "All" ||
                (filter === "Active" && repo.is_active) ||
                (filter === "Inactive" && !repo.is_active);

            return matchesSearch && matchesFilter;
        });
    }, [repositories, search, filter]);

    const activeCount = repositories.filter(
        (repo) => repo.is_active
    ).length;

    const inactiveCount = repositories.length - activeCount;

    const filters = ["All", "Active", "Inactive"];

    const connectGitHub = () => {
        window.location.href =
            "http://localhost:8000/api/v1/installations/github/install";
    };

    return (
        <AppLayout>
            <div className="w-full text-white">
                {/* Page heading */}
                <div className="flex flex-wrap items-center justify-between gap-5">
                    <div>
                        <h1 className="text-3xl font-bold">
                            Repositories
                        </h1>
                        <p className="mt-2 text-sm text-indigo-300">
                            Manage and monitor all your connected repositories.
                        </p>
                    </div>

                    <div className="flex flex-wrap gap-3">
                        <button
                            onClick={connectGitHub}
                            className="flex items-center gap-2 rounded-xl border border-violet-400/30 bg-violet-600/15 px-5 py-3 text-sm font-semibold text-violet-200 transition hover:bg-violet-600/30"
                        >
                            <FaGithub className="h-5 w-5" />
                            Connect GitHub
                        </button>

                        <button
                            onClick={handleSync}
                            disabled={!selectedInstallation || syncing || loadingRepositories}
                            className="flex items-center gap-2 rounded-xl bg-gradient-to-r from-[#6a00ff] to-[#0a7cff] px-5 py-3 text-sm font-semibold shadow-[0_0_20px_rgba(79,70,229,0.35)] transition hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-50"
                        >
                            <RefreshCw
                                className={`h-4 w-4 ${syncing ? "animate-spin" : ""}`}
                            />
                            {syncing ? "Syncing..." : "Sync Repositories"}
                        </button>
                    </div>
                </div>

                {/* Installation selector */}
                {installations.length > 0 && (
                    <div className="mt-7 flex flex-wrap items-center gap-3 rounded-xl border border-violet-400/20 bg-[#100d32]/80 p-4">
                        <Layers className="h-5 w-5 text-violet-400" />
                        <span className="text-sm text-indigo-300">
                            GitHub account:
                        </span>

                        <select
                            value={selectedInstallation}
                            onChange={(e) => {
                                selectedInstallationRef.current = e.target.value;
                                setSelectedInstallation(e.target.value);
                                setSyncMessage("");
                                setSelectedRepo(null);
                            }}
                            className="min-w-40 rounded-lg border border-violet-400/20 bg-[#0c0a29] px-3 py-2 text-sm text-white outline-none focus:border-violet-400"
                        >
                            {installations.map((installation) => (
                                <option
                                    key={installation.installation_id}
                                    value={String(installation.installation_id)}
                                >
                                    {installation.account_login} ({installation.account_type})
                                </option>
                            ))}
                        </select>

                        <span className="text-xs text-indigo-400">
                            Role: {
                                installations.find(
                                    (item) =>
                                        String(item.installation_id) === selectedInstallation
                                )?.access_role || "—"
                            }
                        </span>
                    </div>
                )}

                {/* Summary cards */}
                <div className="mt-8 grid gap-5 sm:grid-cols-2 xl:grid-cols-4">
                    {[
                        {
                            label: "Total Repositories",
                            value: repositories.length,
                            icon: FolderGit2,
                            color: "text-violet-400",
                        },
                        {
                            label: "Active Repositories",
                            value: activeCount,
                            icon: ShieldCheck,
                            color: "text-emerald-400",
                        },
                        {
                            label: "Inactive Repositories",
                            value: inactiveCount,
                            icon: AlertTriangle,
                            color: "text-rose-400",
                        },
                        {
                            label: "Connected Installations",
                            value: installations.length,
                            icon: Sparkles,
                            color: "text-purple-400",
                        },
                    ].map(({ label, value, icon: Icon, color }) => (
                        <div
                            key={label}
                            className="rounded-2xl border border-violet-400/20 bg-gradient-to-br from-[#100d32]/95 to-[#08071f]/95 p-5"
                        >
                            <div className="flex items-center justify-between">
                                <p className="text-sm text-indigo-300">
                                    {label}
                                </p>
                                <Icon className={`h-6 w-6 ${color}`} />
                            </div>
                            <p className="mt-4 text-3xl font-bold">
                                {loadingInstallations || loadingRepositories
                                    ? "—"
                                    : value}
                            </p>
                        </div>
                    ))}
                </div>

                {/* Search and filters */}
                <div className="mt-9 flex flex-col justify-between gap-5 lg:flex-row lg:items-center">
                    <div>
                        <h2 className="text-xl font-bold">
                            Your Repositories
                        </h2>
                        <p className="mt-1 text-xs text-indigo-300">
                            Browse and monitor your connected projects.
                        </p>
                    </div>

                    <div className="flex flex-wrap gap-3">
                        <label className="flex min-w-56 items-center gap-3 rounded-xl border border-indigo-400/20 bg-[#100d38] px-4 py-3">
                            <Search className="h-4 w-4 text-indigo-300" />
                            <input
                                type="search"
                                value={search}
                                onChange={(e) => setSearch(e.target.value)}
                                placeholder="Search repositories..."
                                className="w-full bg-transparent text-sm outline-none placeholder:text-indigo-300/60"
                            />
                        </label>

                        <div className="flex flex-wrap gap-2">
                            {filters.map((item) => (
                                <button
                                    key={item}
                                    onClick={() => setFilter(item)}
                                    className={`rounded-xl border px-3 py-2 text-xs font-semibold transition ${filter === item
                                        ? "border-violet-400/50 bg-violet-600/30 text-white shadow-[0_0_12px_rgba(139,92,246,0.2)]"
                                        : "border-indigo-400/20 bg-[#100d32] text-indigo-300 hover:bg-violet-600/20"
                                        }`}
                                >
                                    {item}
                                </button>
                            ))}
                        </div>
                    </div>
                </div>

                {/* Error message */}
                {error && (
                    <div className="mt-6 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-rose-400/30 bg-rose-500/10 p-4">
                        <p className="text-sm text-rose-300">{error}</p>
                        <button
                            onClick={() => {
                                setError("");
                                if (selectedInstallation) {
                                    const requestId = nextRepositoryRequestId();
                                    loadRepositories({
                                        installationId: selectedInstallation,
                                        requestId,
                                        ...userRepositoryCallbacks,
                                    });
                                }
                            }}
                            className="text-sm font-semibold text-rose-200 hover:text-white"
                        >
                            Try again
                        </button>
                    </div>
                )}

                {/* Sync result */}
                {syncMessage && (
                    <div className="mt-6 rounded-xl border border-emerald-400/30 bg-emerald-500/10 p-4 text-sm text-emerald-300">
                        {syncMessage}
                    </div>
                )}

                {/* Repository cards */}
                <div className="mt-6 grid gap-5 xl:grid-cols-2">
                    {loadingInstallations || loadingRepositories ? (
                        <div className="col-span-full rounded-2xl border border-violet-400/20 bg-[#100d32]/70 p-12 text-center">
                            <RefreshCw className="mx-auto h-9 w-9 animate-spin text-violet-400" />
                            <h3 className="mt-4 font-semibold">
                                Loading repositories...
                            </h3>
                            <p className="mt-2 text-sm text-indigo-300">
                                Fetching your GitHub repository information.
                            </p>
                        </div>
                    ) : installations.length === 0 ? (
                        <div className="col-span-full rounded-2xl border border-violet-400/20 bg-[#100d32]/70 p-12 text-center">
                            <FaGithub className="mx-auto h-10 w-10 text-violet-400" />
                            <h3 className="mt-4 font-semibold">
                                No GitHub installation found
                            </h3>
                            <p className="mt-2 text-sm text-indigo-300">
                                Connect your GitHub account to import your repositories.
                            </p>
                            <button
                                onClick={connectGitHub}
                                className="mt-5 rounded-xl bg-gradient-to-r from-[#6a00ff] to-[#0a7cff] px-5 py-3 text-sm font-semibold"
                            >
                                Connect GitHub
                            </button>
                        </div>
                    ) : filteredRepositories.length > 0 ? (
                        filteredRepositories.map((repo) => (
                            <RepositoryCard
                                key={repo.id}
                                repo={repo}
                                onClick={() => setSelectedRepo(repo)}
                            />
                        ))
                    ) : (
                        <div className="col-span-full rounded-2xl border border-violet-400/20 bg-[#100d32]/70 p-12 text-center">
                            <Search className="mx-auto h-9 w-9 text-violet-400" />
                            <h3 className="mt-4 font-semibold">
                                {repositories.length === 0
                                    ? "No repositories synchronized yet"
                                    : "No repositories found"}
                            </h3>
                            <p className="mt-2 text-sm text-indigo-300">
                                {repositories.length === 0
                                    ? "Use Sync Repositories to fetch your GitHub repositories."
                                    : "Try another search term or filter."}
                            </p>
                            {repositories.length === 0 ? (
                                <button
                                    onClick={handleSync}
                                    disabled={syncing}
                                    className="mt-5 rounded-xl bg-gradient-to-r from-[#6a00ff] to-[#0a7cff] px-5 py-3 text-sm font-semibold disabled:opacity-50"
                                >
                                    {syncing ? "Syncing..." : "Sync Repositories"}
                                </button>
                            ) : (
                                <button
                                    onClick={() => {
                                        setSearch("");
                                        setFilter("All");
                                    }}
                                    className="mt-5 text-sm font-semibold text-violet-400 hover:text-violet-300"
                                >
                                    Clear filters
                                </button>
                            )}
                        </div>
                    )}
                </div>

                <p className="mt-6 text-xs text-indigo-400">
                    Showing {filteredRepositories.length} of {repositories.length} repositories
                </p>

                {/* Repository details popup */}
                <RepositoryDetails
                    repo={selectedRepo}
                    onClose={() => setSelectedRepo(null)}
                />
            </div>
        </AppLayout>
    );
}
