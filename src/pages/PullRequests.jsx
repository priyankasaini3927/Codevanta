
import { useCallback, useEffect, useMemo, useState } from "react";
import api from "../services/api";
import AppLayout from "../components/AppLayout";
import {
    GitPullRequest,
    GitBranch,
    Search,
    Clock,
    XCircle,
    ArrowUpRight,
    Sparkles,
    Filter,
    GitMerge,
    CircleDot,
    ArrowDownWideNarrow,
    FolderGit2,
    X,
    RefreshCw,
    ExternalLink,
} from "lucide-react";

const FILTERS = ["All", "Open", "Merged", "Closed"];

const STATUS_STYLES = {
    Open: "bg-blue-500/10 text-blue-400 border-blue-500/20",
    Merged: "bg-emerald-500/10 text-emerald-400 border-emerald-500/20",
    Closed: "bg-red-500/10 text-red-400 border-red-500/20",
};

const STATUS_ICONS = {
    Open: CircleDot,
    Merged: GitMerge,
    Closed: XCircle,
};

function formatDate(date) {
    if (!date) return "Unknown";

    const parsedDate = new Date(date);

    if (Number.isNaN(parsedDate.getTime())) {
        return "Unknown";
    }

    return parsedDate.toLocaleString(undefined, {
        year: "numeric",
        month: "short",
        day: "numeric",
        hour: "2-digit",
        minute: "2-digit",
    });
}

function formatRelativeTime(date) {
    if (!date) return "Unknown";

    const parsedDate = new Date(date);

    if (Number.isNaN(parsedDate.getTime())) {
        return "Unknown";
    }

    const seconds = Math.floor(
        (Date.now() - parsedDate.getTime()) / 1000
    );

    if (seconds < 60) {
        return "Just now";
    }

    const minutes = Math.floor(seconds / 60);

    if (minutes < 60) {
        return `${minutes} minute${minutes === 1 ? "" : "s"} ago`;
    }

    const hours = Math.floor(minutes / 60);

    if (hours < 24) {
        return `${hours} hour${hours === 1 ? "" : "s"} ago`;
    }

    const days = Math.floor(hours / 24);

    if (days < 7) {
        return `${days} day${days === 1 ? "" : "s"} ago`;
    }

    return formatDate(date);
}

function getStatus(state) {
    if (!state) return "Closed";

    return state.charAt(0).toUpperCase() + state.slice(1).toLowerCase();
}

function getInitials(login) {
    return login?.slice(0, 2).toUpperCase() || "?";
}

function PullRequests() {
    const [dashboard, setDashboard] = useState({
        total: 0,
        open: 0,
        merged: 0,
        closed: 0,
        has_partial_failures: false,
        failed_repositories: [],
        pull_requests: [],
    });

    const [loading, setLoading] = useState(true);
    const [error, setError] = useState("");
    const [search, setSearch] = useState("");
    const [activeFilter, setActiveFilter] = useState("All");
    const [selectedRepo, setSelectedRepo] = useState("All");
    const [sortOrder, setSortOrder] = useState("newest");
    const [selectedPR, setSelectedPR] = useState(null);

    // Initial API request.
    useEffect(() => {
        let cancelled = false;

        api.get("/pull-requests")
            .then((response) => {
                if (!response.data?.success || !response.data?.data) {
                    throw new Error(
                        response.data?.message ||
                        "Unable to load pull requests."
                    );
                }

                if (!cancelled) {
                    setDashboard({
                        total: response.data.data.total ?? 0,
                        open: response.data.data.open ?? 0,
                        merged: response.data.data.merged ?? 0,
                        closed: response.data.data.closed ?? 0,
                        has_partial_failures:
                            response.data.data.has_partial_failures ?? false,
                        failed_repositories:
                            response.data.data.failed_repositories ?? [],
                        pull_requests:
                            response.data.data.pull_requests ?? [],
                    });

                    setError("");
                }
            })
            .catch((err) => {
                if (cancelled) return;

                console.error("Failed to fetch pull requests:", err);

                setError(
                    err.response?.data?.message ||
                    err.message ||
                    "Unable to load pull requests. Please try again."
                );
            })
            .finally(() => {
                if (!cancelled) {
                    setLoading(false);
                }
            });

        return () => {
            cancelled = true;
        };
    }, []);

    // Refresh and retry API request.
    const fetchPullRequests = useCallback(async () => {
        try {
            setLoading(true);
            setError("");

            const response = await api.get("/pull-requests");

            if (!response.data?.success || !response.data?.data) {
                throw new Error(
                    response.data?.message ||
                    "Unable to load pull requests."
                );
            }

            setDashboard({
                total: response.data.data.total ?? 0,
                open: response.data.data.open ?? 0,
                merged: response.data.data.merged ?? 0,
                closed: response.data.data.closed ?? 0,
                has_partial_failures:
                    response.data.data.has_partial_failures ?? false,
                failed_repositories:
                    response.data.data.failed_repositories ?? [],
                pull_requests:
                    response.data.data.pull_requests ?? [],
            });
        } catch (err) {
            console.error("Failed to fetch pull requests:", err);

            setError(
                err.response?.data?.message ||
                err.message ||
                "Unable to load pull requests. Please try again."
            );
        } finally {
            setLoading(false);
        }
    }, []);

    const pullRequests = useMemo(
        () => dashboard.pull_requests ?? [],
        [dashboard.pull_requests]
    );

    const repositories = useMemo(
        () => [
            "All",
            ...new Set(
                pullRequests.map(
                    (pr) => pr.repository?.repository_full_name
                ).filter(Boolean)
            ),
        ],
        [pullRequests]
    );

    const filteredRequests = useMemo(() => {
        const query = search.trim().toLowerCase();

        return pullRequests
            .filter((pr) => {
                const searchableText = [
                    pr.number,
                    pr.title,
                    pr.author?.login,
                    pr.repository?.repository_full_name,
                    pr.source_branch,
                    pr.target_branch,
                    pr.body || "",
                ]
                    .join(" ")
                    .toLowerCase();

                const status = getStatus(pr.state);

                const matchesSearch = searchableText.includes(query);
                const matchesStatus =
                    activeFilter === "All" || status === activeFilter;
                const matchesRepo =
                    selectedRepo === "All" ||
                    pr.repository?.repository_full_name === selectedRepo;

                return matchesSearch && matchesStatus && matchesRepo;
            })
            .sort((a, b) => {
                const first = new Date(a.updated_at).getTime() || 0;
                const second = new Date(b.updated_at).getTime() || 0;

                return sortOrder === "newest"
                    ? second - first
                    : first - second;
            });
    }, [pullRequests, search, activeFilter, selectedRepo, sortOrder]);

    const stats = [
        {
            label: "Total Requests",
            value: dashboard.total,
            icon: GitPullRequest,
            color: "text-purple-400",
            bg: "bg-purple-500/10",
            detail: "Across all repositories",
            filter: "All",
        },
        {
            label: "Open",
            value: dashboard.open,
            icon: CircleDot,
            color: "text-blue-400",
            bg: "bg-blue-500/10",
            detail: "Currently open",
            filter: "Open",
        },
        {
            label: "Merged",
            value: dashboard.merged,
            icon: GitMerge,
            color: "text-emerald-400",
            bg: "bg-emerald-500/10",
            detail: "Successfully integrated",
            filter: "Merged",
        },
        {
            label: "Closed",
            value: dashboard.closed,
            icon: XCircle,
            color: "text-red-400",
            bg: "bg-red-500/10",
            detail: "Closed without merging",
            filter: "Closed",
        },
    ];

    const clearFilters = () => {
        setSearch("");
        setActiveFilter("All");
        setSelectedRepo("All");
        setSortOrder("newest");
    };

    return (
        <AppLayout>
            <div className="w-full text-white">
                <div className="max-w-[1500px] mx-auto">

                    {/* Header */}
                    <div className="flex flex-col md:flex-row md:items-center md:justify-between gap-5 mb-9">
                        <div>
                            <div className="flex items-center gap-2 text-purple-400 text-sm mb-2">
                                <Sparkles size={15} />
                                Repository Collaboration
                            </div>

                            <h1 className="text-3xl md:text-4xl font-bold">
                                Pull Requests
                            </h1>

                            <p className="text-gray-400 mt-2">
                                Review code changes and track contributions across repositories.
                            </p>
                        </div>

                        <div className="flex items-center gap-3 flex-wrap">
                            <button
                                type="button"
                                onClick={fetchPullRequests}
                                disabled={loading}
                                className="flex items-center gap-2 px-4 py-3 rounded-xl bg-[#111126] border border-purple-500/20 text-gray-300 hover:text-white hover:border-purple-400/50 transition text-sm disabled:opacity-50"
                            >
                                <RefreshCw
                                    size={16}
                                    className={loading ? "animate-spin" : ""}
                                />
                                Refresh
                            </button>

                            <div className="flex items-center gap-2 px-4 py-3 rounded-xl bg-purple-500/10 border border-purple-500/20 text-purple-300 text-sm">
                                <GitPullRequest size={17} />
                                Pull Request Center
                            </div>
                        </div>
                    </div>

                    {/* Statistics */}
                    <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-5 mb-9">
                        {stats.map((stat) => {
                            const Icon = stat.icon;
                            const isActive = activeFilter === stat.filter;

                            return (
                                <button
                                    type="button"
                                    key={stat.label}
                                    onClick={() => setActiveFilter(stat.filter)}
                                    aria-pressed={isActive}
                                    disabled={loading || Boolean(error)}
                                    className={`text-left bg-[#111126] border rounded-2xl p-5 transition hover:border-purple-500/50 hover:bg-[#17152f] disabled:opacity-50 ${isActive
                                            ? "border-purple-500/60 shadow-lg shadow-purple-900/20"
                                            : "border-purple-500/15"
                                        }`}
                                >
                                    <div className="flex items-center justify-between mb-5">
                                        <span className="text-gray-400 text-sm">
                                            {stat.label}
                                        </span>

                                        <div className={`p-2.5 rounded-xl ${stat.bg}`}>
                                            <Icon size={19} className={stat.color} />
                                        </div>
                                    </div>

                                    <h2 className="text-3xl font-bold mb-2">
                                        {loading ? "—" : stat.value}
                                    </h2>

                                    <p className="text-gray-500 text-xs">
                                        {stat.detail}
                                    </p>
                                </button>
                            );
                        })}
                    </div>

                    {/* Pull Requests Panel */}
                    <div className="bg-[#111126] border border-purple-500/15 rounded-2xl overflow-hidden">

                        {/* Panel Header */}
                        <div className="p-5 md:p-6 border-b border-purple-500/10">
                            <div className="flex flex-col lg:flex-row lg:items-center lg:justify-between gap-5">
                                <div>
                                    <h2 className="text-xl font-semibold">
                                        All Pull Requests
                                    </h2>

                                    <p className="text-gray-500 text-sm mt-1">
                                        Live pull request activity from your connected GitHub repositories
                                    </p>
                                </div>

                                {/* Search */}
                                <div className="relative w-full lg:w-80">
                                    <Search
                                        size={18}
                                        className="absolute left-4 top-1/2 -translate-y-1/2 text-gray-500"
                                    />

                                    <input
                                        value={search}
                                        onChange={(e) => setSearch(e.target.value)}
                                        placeholder="Search pull requests..."
                                        aria-label="Search pull requests"
                                        className="w-full bg-[#09091B] border border-purple-500/20 rounded-xl py-3 pl-11 pr-10 text-sm text-white outline-none focus:border-purple-400/60 transition"
                                    />

                                    {search && (
                                        <button
                                            type="button"
                                            onClick={() => setSearch("")}
                                            aria-label="Clear search"
                                            className="absolute right-3 top-1/2 -translate-y-1/2 text-gray-500 hover:text-white"
                                        >
                                            <X size={16} />
                                        </button>
                                    )}
                                </div>
                            </div>

                            {/* Status Filters */}
                            <div className="flex flex-wrap items-center gap-2 mt-6">
                                <div className="flex items-center gap-2 text-gray-400 text-sm mr-2">
                                    <Filter size={15} />
                                    Filter:
                                </div>

                                {FILTERS.map((filter) => (
                                    <button
                                        type="button"
                                        key={filter}
                                        onClick={() => setActiveFilter(filter)}
                                        aria-pressed={activeFilter === filter}
                                        className={`px-4 py-2 rounded-lg text-sm transition ${activeFilter === filter
                                                ? "bg-purple-600 text-white shadow-lg shadow-purple-900/30"
                                                : "bg-[#1A1A32] text-gray-400 hover:text-white hover:bg-[#252541]"
                                            }`}
                                    >
                                        {filter}
                                    </button>
                                ))}
                            </div>

                            {/* Repository and Sorting */}
                            <div className="flex flex-col sm:flex-row sm:items-center gap-3 mt-5">
                                <div className="relative flex-1 sm:max-w-xs">
                                    <FolderGit2
                                        size={16}
                                        className="absolute left-3 top-1/2 -translate-y-1/2 text-purple-400 pointer-events-none"
                                    />

                                    <select
                                        value={selectedRepo}
                                        onChange={(e) => setSelectedRepo(e.target.value)}
                                        aria-label="Filter by repository"
                                        className="w-full appearance-none bg-[#09091B] border border-purple-500/20 rounded-xl py-3 pl-10 pr-4 text-sm text-gray-300 outline-none focus:border-purple-400/60"
                                    >
                                        {repositories.map((repo) => (
                                            <option key={repo} value={repo}>
                                                {repo === "All" ? "All repositories" : repo}
                                            </option>
                                        ))}
                                    </select>
                                </div>

                                <div className="relative flex-1 sm:max-w-xs">
                                    <ArrowDownWideNarrow
                                        size={16}
                                        className="absolute left-3 top-1/2 -translate-y-1/2 text-purple-400 pointer-events-none"
                                    />

                                    <select
                                        value={sortOrder}
                                        onChange={(e) => setSortOrder(e.target.value)}
                                        aria-label="Sort pull requests"
                                        className="w-full appearance-none bg-[#09091B] border border-purple-500/20 rounded-xl py-3 pl-10 pr-4 text-sm text-gray-300 outline-none focus:border-purple-400/60"
                                    >
                                        <option value="newest">Recently updated</option>
                                        <option value="oldest">Oldest updated</option>
                                    </select>
                                </div>

                                {(search || activeFilter !== "All" || selectedRepo !== "All" || sortOrder !== "newest") && (
                                    <button
                                        type="button"
                                        onClick={clearFilters}
                                        className="text-sm text-purple-400 hover:text-purple-300 px-2 py-2"
                                    >
                                        Clear all
                                    </button>
                                )}
                            </div>
                        </div>

                        {/* Repository Failure Warning */}
                        {!loading &&
                            !error &&
                            dashboard.failed_repositories?.length > 0 && (
                                <div className="mx-5 mt-5 p-4 rounded-xl bg-yellow-500/10 border border-yellow-500/30">
                                    <div className="flex items-start gap-3">
                                        <XCircle
                                            size={20}
                                            className="text-yellow-400 shrink-0 mt-0.5"
                                        />

                                        <div className="min-w-0">
                                            <h3 className="text-sm font-semibold text-yellow-300">
                                                Some repositories could not be loaded
                                            </h3>

                                            <p className="text-sm text-yellow-200/80 mt-1">
                                                Pull request data may be incomplete. Failed repositories:
                                            </p>

                                            <ul className="mt-2 space-y-1">
                                                {dashboard.failed_repositories.map((repo) => (
                                                    <li
                                                        key={repo}
                                                        className="text-xs text-yellow-200 break-all"
                                                    >
                                                        • {repo}
                                                    </li>
                                                ))}
                                            </ul>

                                            <button
                                                type="button"
                                                onClick={fetchPullRequests}
                                                disabled={loading}
                                                className="mt-3 text-xs font-semibold text-yellow-300 hover:text-yellow-200 disabled:opacity-50"
                                            >
                                                Retry loading
                                            </button>
                                        </div>
                                    </div>
                                </div>
                            )}

                        {/* Loading */}
                        {loading && (
                            <div className="py-16 text-center">
                                <RefreshCw
                                    size={30}
                                    className="mx-auto text-purple-400 animate-spin mb-4"
                                />

                                <p className="text-gray-300 font-medium">
                                    Loading pull requests...
                                </p>

                                <p className="text-sm text-gray-500 mt-2">
                                    Fetching data from your connected GitHub repositories.
                                </p>
                            </div>
                        )}

                        {/* Error */}
                        {!loading && error && (
                            <div className="py-16 px-5 text-center">
                                <XCircle
                                    size={35}
                                    className="mx-auto text-red-400 mb-4"
                                />

                                <h3 className="text-lg font-semibold">
                                    Unable to load pull requests
                                </h3>

                                <p className="text-sm text-gray-400 mt-2 max-w-lg mx-auto">
                                    {error}
                                </p>

                                <button
                                    type="button"
                                    onClick={fetchPullRequests}
                                    className="mt-5 inline-flex items-center gap-2 px-4 py-2.5 rounded-xl bg-purple-600 hover:bg-purple-500 text-white text-sm transition"
                                >
                                    <RefreshCw size={15} />
                                    Try again
                                </button>
                            </div>
                        )}

                        {/* Request List */}
                        {!loading && !error && (
                            <div className="divide-y divide-purple-500/10">
                                {filteredRequests.length > 0 ? (
                                    filteredRequests.map((pr) => {
                                        const status = getStatus(pr.state);
                                        const StatusIcon =
                                            STATUS_ICONS[status] || CircleDot;

                                        return (
                                            <button
                                                type="button"
                                                key={`${pr.repository.repository_id}-${pr.id}`}
                                                onClick={() => setSelectedPR(pr)}
                                                className="w-full text-left p-5 md:p-6 hover:bg-purple-500/[0.07] transition cursor-pointer focus:outline-none focus:bg-purple-500/[0.07]"
                                            >
                                                <div className="flex flex-col xl:flex-row xl:items-start xl:justify-between gap-5">
                                                    <div className="flex gap-4 min-w-0">
                                                        <div className="mt-1 shrink-0">
                                                            <GitPullRequest
                                                                size={22}
                                                                className="text-purple-400"
                                                            />
                                                        </div>

                                                        <div className="min-w-0">
                                                            <div className="flex flex-wrap items-center gap-2 mb-2">
                                                                <span className="text-xs text-purple-400 font-medium">
                                                                    #{pr.number}
                                                                </span>

                                                                <span className="text-gray-600">
                                                                    •
                                                                </span>

                                                                <span className="text-xs text-gray-400">
                                                                    {pr.repository.repository_full_name}
                                                                </span>

                                                                {pr.draft && (
                                                                    <span className="text-xs px-2 py-1 rounded-md bg-gray-500/10 text-gray-400 border border-gray-500/20">
                                                                        Draft
                                                                    </span>
                                                                )}
                                                            </div>

                                                            <h3 className="font-semibold text-white mb-2">
                                                                {pr.title}
                                                            </h3>

                                                            <p className="text-sm text-gray-400 leading-relaxed max-w-3xl line-clamp-2">
                                                                {pr.body || "No description provided."}
                                                            </p>

                                                            {/* Branch Information */}
                                                            <div className="flex flex-wrap items-center gap-2 mt-4">
                                                                <span className="flex items-center gap-2 text-xs bg-[#202039] text-gray-300 px-3 py-2 rounded-lg max-w-full break-all">
                                                                    <GitBranch
                                                                        size={13}
                                                                        className="text-purple-400 shrink-0"
                                                                    />
                                                                    {pr.source_branch}
                                                                </span>

                                                                <span className="text-gray-500 text-xs">
                                                                    →
                                                                </span>

                                                                <span className="text-xs bg-[#202039] text-gray-300 px-3 py-2 rounded-lg break-all">
                                                                    {pr.target_branch}
                                                                </span>
                                                            </div>

                                                            {/* Status */}
                                                            <div className="flex flex-wrap items-center gap-3 mt-4">
                                                                <span className={`flex items-center gap-1.5 text-xs px-2.5 py-1.5 rounded-md border ${STATUS_STYLES[status] || STATUS_STYLES.Closed}`}>
                                                                    <StatusIcon size={13} />
                                                                    {status}
                                                                </span>

                                                                <span className="text-xs text-gray-500">
                                                                    Updated {formatRelativeTime(pr.updated_at)}
                                                                </span>
                                                            </div>
                                                        </div>
                                                    </div>

                                                    {/* Author and Time */}
                                                    <div className="flex items-center justify-between xl:justify-end gap-5 xl:min-w-[170px] xl:pt-2">
                                                        <div className="text-right">
                                                            <p className="text-xs text-gray-500 mb-2">
                                                                {formatRelativeTime(pr.created_at)}
                                                            </p>

                                                            <div className="flex items-center justify-end gap-2">
                                                                {pr.author?.avatar_url ? (
                                                                    <img
                                                                        src={pr.author.avatar_url}
                                                                        alt={`${pr.author.login}'s avatar`}
                                                                        className="w-7 h-7 rounded-full object-cover"
                                                                    />
                                                                ) : (
                                                                    <div className="w-7 h-7 rounded-full bg-gradient-to-br from-purple-500 to-blue-600 flex items-center justify-center text-xs font-semibold">
                                                                        {getInitials(pr.author?.login)}
                                                                    </div>
                                                                )}

                                                                <span className="text-xs text-gray-400">
                                                                    {pr.author?.login || "Unknown"}
                                                                </span>
                                                            </div>
                                                        </div>

                                                        <ArrowUpRight
                                                            size={18}
                                                            className="text-gray-500"
                                                        />
                                                    </div>
                                                </div>
                                            </button>
                                        );
                                    })
                                ) : (
                                    <div className="py-16 px-5 text-center">
                                        <GitPullRequest
                                            size={35}
                                            className="mx-auto text-purple-400 mb-4"
                                        />

                                        <h3 className="text-lg font-semibold">
                                            {pullRequests.length === 0
                                                ? dashboard.failed_repositories?.length > 0
                                                    ? "Unable to load pull requests"
                                                    : "No pull requests yet"
                                                : "No pull requests found"}
                                        </h3>

                                        <p className="text-sm text-gray-500 mt-2">
                                            {pullRequests.length === 0
                                                ? dashboard.failed_repositories?.length > 0
                                                    ? "All repository requests failed. Check the failed repositories above and try again."
                                                    : "No pull requests were found in your accessible repositories."
                                                : "Try changing your search or filter."}
                                        </p>

                                        {pullRequests.length > 0 && (
                                            <button
                                                type="button"
                                                onClick={clearFilters}
                                                className="mt-5 text-purple-400 text-sm hover:text-purple-300"
                                            >
                                                Clear filters
                                            </button>
                                        )}

                                        {pullRequests.length === 0 &&
                                            dashboard.failed_repositories?.length > 0 && (
                                                <button
                                                    type="button"
                                                    onClick={fetchPullRequests}
                                                    className="mt-5 inline-flex items-center gap-2 px-4 py-2.5 rounded-xl bg-purple-600 hover:bg-purple-500 text-white text-sm transition"
                                                >
                                                    <RefreshCw size={15} />
                                                    Retry
                                                </button>
                                            )}
                                    </div>
                                )}
                            </div>
                        )}

                        {/* Footer */}
                        {!loading && !error && (
                            <div className="px-6 py-4 border-t border-purple-500/10 text-xs text-gray-500">
                                Showing {filteredRequests.length} of {dashboard.total} pull requests
                            </div>
                        )}
                    </div>

                    {/* Integration Notice */}
                    {!loading && !error && (
                        <div className="mt-6 flex items-start gap-2 text-xs text-gray-500">
                            <Sparkles
                                size={14}
                                className="text-purple-400 shrink-0 mt-0.5"
                            />

                            <span>
                                Live GitHub data. Pull requests are fetched from repositories accessible through your connected GitHub installations.
                            </span>
                        </div>
                    )}
                </div>
            </div>

            {/* Pull Request Details Modal */}
            {selectedPR && (
                <div
                    className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 backdrop-blur-sm p-4"
                    onClick={() => setSelectedPR(null)}
                >
                    <div
                        role="dialog"
                        aria-modal="true"
                        aria-labelledby="pr-modal-title"
                        onClick={(e) => e.stopPropagation()}
                        className="w-full max-w-2xl max-h-[90vh] overflow-y-auto bg-[#111126] border border-purple-500/30 rounded-2xl shadow-2xl shadow-purple-950/40"
                    >
                        {/* Modal Header */}
                        <div className="flex items-start justify-between gap-4 p-6 border-b border-purple-500/15">
                            <div className="min-w-0">
                                <div className="flex items-center gap-2 text-purple-400 text-sm mb-2">
                                    <GitPullRequest size={17} />
                                    #{selectedPR.number}
                                </div>

                                <h2
                                    id="pr-modal-title"
                                    className="text-xl md:text-2xl font-bold text-white"
                                >
                                    {selectedPR.title}
                                </h2>

                                <p className="text-sm text-gray-400 mt-2">
                                    {selectedPR.repository.repository_full_name}
                                </p>
                            </div>

                            <button
                                type="button"
                                onClick={() => setSelectedPR(null)}
                                aria-label="Close pull request details"
                                className="p-2 rounded-lg bg-[#202039] text-gray-400 hover:text-white hover:bg-purple-500/20 transition shrink-0"
                            >
                                <X size={19} />
                            </button>
                        </div>

                        <div className="p-6 space-y-6">

                            {/* Status */}
                            <div>
                                <p className="text-xs uppercase tracking-wider text-gray-500 mb-3">
                                    Pull Request Status
                                </p>

                                {(() => {
                                    const status = getStatus(selectedPR.state);
                                    const StatusIcon =
                                        STATUS_ICONS[status] || CircleDot;

                                    return (
                                        <span className={`inline-flex items-center gap-2 text-sm px-3 py-2 rounded-lg border ${STATUS_STYLES[status] || STATUS_STYLES.Closed}`}>
                                            <StatusIcon size={15} />
                                            {status}
                                        </span>
                                    );
                                })()}
                            </div>

                            {/* Description */}
                            <div>
                                <h3 className="text-sm font-semibold text-white mb-2">
                                    Description
                                </h3>

                                <p className="text-sm text-gray-400 leading-relaxed whitespace-pre-wrap break-words">
                                    {selectedPR.body || "No description provided."}
                                </p>
                            </div>

                            {/* Branch Comparison */}
                            <div>
                                <h3 className="text-sm font-semibold text-white mb-3">
                                    Branch Comparison
                                </h3>

                                <div className="flex flex-col sm:flex-row items-stretch sm:items-center gap-3">
                                    <div className="flex-1 bg-[#202039] border border-purple-500/10 rounded-xl p-4">
                                        <p className="text-xs text-gray-500 mb-2">
                                            Source branch
                                        </p>

                                        <div className="flex items-center gap-2 text-sm text-purple-300 break-all">
                                            <GitBranch size={15} className="shrink-0" />
                                            {selectedPR.source_branch}
                                        </div>
                                    </div>

                                    <span className="text-gray-500 text-center">
                                        →
                                    </span>

                                    <div className="flex-1 bg-[#202039] border border-purple-500/10 rounded-xl p-4">
                                        <p className="text-xs text-gray-500 mb-2">
                                            Target branch
                                        </p>

                                        <div className="flex items-center gap-2 text-sm text-purple-300 break-all">
                                            <GitBranch size={15} className="shrink-0" />
                                            {selectedPR.target_branch}
                                        </div>
                                    </div>
                                </div>
                            </div>

                            {/* Author */}
                            <div>
                                <h3 className="text-sm font-semibold text-white mb-3">
                                    Author
                                </h3>

                                <div className="bg-[#202039] rounded-xl p-4 flex items-center gap-3">
                                    {selectedPR.author?.avatar_url ? (
                                        <img
                                            src={selectedPR.author.avatar_url}
                                            alt={`${selectedPR.author.login}'s avatar`}
                                            className="w-10 h-10 rounded-full object-cover"
                                        />
                                    ) : (
                                        <div className="w-10 h-10 rounded-full bg-gradient-to-br from-purple-500 to-blue-600 flex items-center justify-center text-sm font-semibold">
                                            {getInitials(selectedPR.author?.login)}
                                        </div>
                                    )}

                                    <div>
                                        <p className="text-sm text-white font-medium">
                                            {selectedPR.author?.login || "Unknown"}
                                        </p>

                                        {selectedPR.author?.html_url && (
                                            <a
                                                href={selectedPR.author.html_url}
                                                target="_blank"
                                                rel="noreferrer"
                                                onClick={(e) => e.stopPropagation()}
                                                className="text-xs text-purple-400 hover:text-purple-300"
                                            >
                                                View GitHub profile
                                            </a>
                                        )}
                                    </div>
                                </div>
                            </div>

                            {/* Activity */}
                            <div>
                                <h3 className="text-sm font-semibold text-white mb-3">
                                    Activity
                                </h3>

                                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                                    <div className="bg-[#202039] rounded-xl p-4">
                                        <p className="text-xs text-gray-500 mb-2">
                                            Created
                                        </p>

                                        <div className="flex items-center gap-2 text-sm text-gray-300">
                                            <Clock size={15} className="text-purple-400" />
                                            {formatDate(selectedPR.created_at)}
                                        </div>
                                    </div>

                                    <div className="bg-[#202039] rounded-xl p-4">
                                        <p className="text-xs text-gray-500 mb-2">
                                            Last updated
                                        </p>

                                        <div className="flex items-center gap-2 text-sm text-gray-300">
                                            <Clock size={15} className="text-purple-400" />
                                            {formatDate(selectedPR.updated_at)}
                                        </div>
                                    </div>

                                    {selectedPR.merged_at && (
                                        <div className="bg-[#202039] rounded-xl p-4">
                                            <p className="text-xs text-gray-500 mb-2">
                                                Merged at
                                            </p>

                                            <p className="text-sm text-emerald-400">
                                                {formatDate(selectedPR.merged_at)}
                                            </p>
                                        </div>
                                    )}

                                    {selectedPR.closed_at && (
                                        <div className="bg-[#202039] rounded-xl p-4">
                                            <p className="text-xs text-gray-500 mb-2">
                                                Closed at
                                            </p>

                                            <p className="text-sm text-gray-300">
                                                {formatDate(selectedPR.closed_at)}
                                            </p>
                                        </div>
                                    )}
                                </div>
                            </div>
                        </div>

                        {/* Modal Footer */}
                        <div className="flex flex-wrap justify-end gap-3 p-5 border-t border-purple-500/15">
                            <a
                                href={selectedPR.html_url}
                                target="_blank"
                                rel="noreferrer"
                                onClick={(e) => e.stopPropagation()}
                                className="inline-flex items-center gap-2 px-5 py-2.5 rounded-xl bg-[#202039] hover:bg-purple-500/20 text-purple-300 text-sm font-medium transition"
                            >
                                <ExternalLink size={15} />
                                Open on GitHub
                            </a>

                            <button
                                type="button"
                                onClick={() => setSelectedPR(null)}
                                className="px-5 py-2.5 rounded-xl bg-purple-600 hover:bg-purple-500 text-white text-sm font-medium transition"
                            >
                                Close Details
                            </button>
                        </div>
                    </div>
                </div>
            )}
        </AppLayout>
    );
}

export default PullRequests;
