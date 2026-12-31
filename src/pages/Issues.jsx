
import { useState, useEffect, useCallback, useMemo } from "react";
import AppLayout from "../components/AppLayout";
import api from "../services/api";
import {
    Search,
    AlertCircle,
    AlertTriangle,
    Bug,
    Clock,
    GitBranch,
    Filter,
    ArrowUpRight,
    ShieldAlert,
    Sparkles,
    X,
    RefreshCw,
    ExternalLink,
    FileCode2,
} from "lucide-react";

const severityStyles = {
    critical: "bg-red-500/10 text-red-400 border-red-500/20",
    high: "bg-orange-500/10 text-orange-400 border-orange-500/20",
    medium: "bg-yellow-500/10 text-yellow-400 border-yellow-500/20",
    low: "bg-blue-500/10 text-blue-400 border-blue-500/20",
    info: "bg-cyan-500/10 text-cyan-400 border-cyan-500/20",
};

const statusStyles = {
    open: "bg-red-500/10 text-red-400",
    closed: "bg-emerald-500/10 text-emerald-400",
};

function formatDate(date) {
    if (!date) return "Unknown";

    const parsed = new Date(date);

    if (Number.isNaN(parsed.getTime())) return "Unknown";

    return parsed.toLocaleString();
}

function timeAgo(date) {
    if (!date) return "Unknown";

    const timestamp = new Date(date).getTime();

    if (Number.isNaN(timestamp)) return "Unknown";

    const seconds = Math.floor((Date.now() - timestamp) / 1000);

    if (seconds < 60) return "Just now";
    if (seconds < 3600) return `${Math.floor(seconds / 60)} minutes ago`;
    if (seconds < 86400) return `${Math.floor(seconds / 3600)} hours ago`;
    if (seconds < 604800) return `${Math.floor(seconds / 86400)} days ago`;

    return new Date(date).toLocaleDateString();
}

function normalizeFinding(finding) {
    return {
        id: `AI-${finding.id}`,
        originalId: finding.id,
        source: "AI",
        title: finding.title,
        description: finding.description,
        repo: finding.repository?.repository_name || "Unknown repository",
        fullRepo: finding.repository?.repository_full_name || "",
        repoUrl: finding.repository?.repository_url || "",
        severity: finding.severity?.toLowerCase() || "info",
        status: finding.status?.toLowerCase() || "open",
        type: finding.category || "Code analysis",
        time: timeAgo(finding.created_at),
        reported: finding.created_at,
        filePath: finding.file_path,
        lineNumber: finding.line_number,
        ruleId: finding.rule_id,
        commitSha: finding.commit_sha,
        externalUrl: null,
        assignees: [],
        labels: [],
        comments: 0,
    };
}

function normalizeGitHubIssue(issue) {
    return {
        id: `GH-${issue.number}-${issue.repository?.repository_id || issue.id}`,
        originalId: issue.id,
        number: issue.number,
        source: "GitHub",
        title: issue.title,
        description: issue.body || "No description provided.",
        repo: issue.repository?.repository_name || "Unknown repository",
        fullRepo: issue.repository?.repository_full_name || "",
        repoUrl: issue.repository?.repository_url || "",
        severity: null,
        status: issue.state?.toLowerCase() || "open",
        type: "GitHub Issue",
        time: timeAgo(issue.created_at),
        reported: issue.created_at,
        filePath: null,
        lineNumber: null,
        ruleId: null,
        commitSha: null,
        externalUrl: issue.html_url,
        assignees: issue.assignees || [],
        labels: issue.labels || [],
        comments: issue.comments || 0,
        stateReason: issue.state_reason,
        updatedAt: issue.updated_at,
        closedAt: issue.closed_at,
    };
}

function IssueDetails({ issue, onClose }) {
    if (!issue) return null;

    const isAI = issue.source === "AI";

    const SeverityIcon =
        issue.severity === "critical" ? ShieldAlert : AlertCircle;

    return (
        <div
            className="fixed inset-0 z-[100] flex items-center justify-center bg-black/70 p-4 backdrop-blur-sm"
            onClick={onClose}
        >
            <div
                role="dialog"
                aria-modal="true"
                aria-labelledby="issue-modal-title"
                onClick={(e) => e.stopPropagation()}
                className="max-h-[90vh] w-full max-w-2xl overflow-y-auto rounded-2xl border border-purple-500/30 bg-gradient-to-br from-[#171333] to-[#080817] p-6 shadow-[0_0_50px_rgba(139,92,246,0.2)] sm:p-8"
            >
                <div className="flex items-start justify-between gap-4">
                    <div>
                        <div className="flex flex-wrap items-center gap-2">
                            <span className="text-sm font-semibold text-purple-400">
                                {isAI ? issue.id : `#${issue.number}`}
                            </span>

                            <span
                                className={`rounded-md px-2 py-1 text-xs ${isAI
                                    ? "bg-purple-500/10 text-purple-300"
                                    : "bg-gray-500/10 text-gray-300"
                                    }`}
                            >
                                {isAI ? "CodeVanta AI" : "GitHub"}
                            </span>
                        </div>

                        <h2
                            id="issue-modal-title"
                            className="mt-3 text-xl font-bold sm:text-2xl"
                        >
                            {issue.title}
                        </h2>
                    </div>

                    <button
                        onClick={onClose}
                        aria-label="Close issue details"
                        className="rounded-lg border border-purple-500/20 p-2 text-gray-400 transition hover:bg-purple-500/20 hover:text-white"
                    >
                        <X size={20} />
                    </button>
                </div>

                <div className="mt-5 rounded-xl border border-purple-500/15 bg-[#0d0c25] p-4">
                    <p className="whitespace-pre-wrap break-words text-sm leading-relaxed text-gray-300">
                        {issue.description}
                    </p>
                </div>

                <div className="mt-5 flex flex-wrap gap-2">
                    {isAI && (
                        <span
                            className={`flex items-center gap-2 rounded-lg border px-3 py-2 text-xs font-semibold ${severityStyles[issue.severity] ||
                                severityStyles.info
                                }`}
                        >
                            <SeverityIcon size={14} />
                            {issue.severity} Severity
                        </span>
                    )}

                    <span
                        className={`rounded-lg px-3 py-2 text-xs font-semibold ${statusStyles[issue.status] ||
                            "bg-purple-500/10 text-purple-300"
                            }`}
                    >
                        {issue.status}
                    </span>

                    <span className="rounded-lg bg-[#252541] px-3 py-2 text-xs text-gray-300">
                        {issue.type}
                    </span>
                </div>

                <div className="mt-6 grid grid-cols-1 gap-4 sm:grid-cols-2">
                    <div className="rounded-xl border border-purple-500/15 bg-[#0d0c25] p-4">
                        <p className="text-xs text-gray-500">Repository</p>
                        <p className="mt-2 flex items-center gap-2 break-all font-semibold">
                            <GitBranch
                                size={17}
                                className="shrink-0 text-purple-400"
                            />
                            {issue.fullRepo || issue.repo}
                        </p>
                    </div>

                    <div className="rounded-xl border border-purple-500/15 bg-[#0d0c25] p-4">
                        <p className="text-xs text-gray-500">Source</p>
                        <p className="mt-2 flex items-center gap-2 font-semibold">
                            <GitBranch
                                size={17}
                                className="text-purple-400"
                            />
                            {isAI ? "CodeVanta Analysis" : "GitHub Issues"}
                        </p>
                    </div>

                    <div className="rounded-xl border border-purple-500/15 bg-[#0d0c25] p-4">
                        <p className="text-xs text-gray-500">Reported</p>
                        <p className="mt-2 flex items-center gap-2 text-sm font-semibold">
                            <Clock size={16} className="text-blue-400" />
                            {formatDate(issue.reported)}
                        </p>
                    </div>

                    <div className="rounded-xl border border-purple-500/15 bg-[#0d0c25] p-4">
                        <p className="text-xs text-gray-500">
                            {isAI ? "Analysis category" : "Comments"}
                        </p>
                        <p className="mt-2 font-semibold">
                            {isAI ? issue.type : issue.comments}
                        </p>
                    </div>
                </div>

                {isAI && (
                    <div className="mt-5 rounded-xl border border-purple-500/15 bg-[#0d0c25] p-4">
                        <p className="text-xs font-semibold text-purple-300">
                            Code location
                        </p>

                        <p className="mt-2 flex items-center gap-2 break-all text-sm text-gray-300">
                            <FileCode2
                                size={16}
                                className="shrink-0 text-purple-400"
                            />
                            {issue.filePath}
                            {issue.lineNumber
                                ? `:${issue.lineNumber}`
                                : ""}
                        </p>

                        <p className="mt-3 text-xs text-gray-500">
                            Rule: {issue.ruleId}
                        </p>

                        {issue.commitSha && (
                            <p className="mt-2 break-all text-xs text-gray-500">
                                Commit: {issue.commitSha}
                            </p>
                        )}
                    </div>
                )}

                {!isAI && (
                    <div className="mt-5 space-y-4">
                        {issue.labels.length > 0 && (
                            <div>
                                <p className="mb-2 text-xs text-gray-500">
                                    Labels
                                </p>
                                <div className="flex flex-wrap gap-2">
                                    {issue.labels.map((label) => (
                                        <span
                                            key={label}
                                            className="rounded-md bg-purple-500/10 px-2.5 py-1 text-xs text-purple-300"
                                        >
                                            {label}
                                        </span>
                                    ))}
                                </div>
                            </div>
                        )}

                        <div>
                            <p className="mb-2 text-xs text-gray-500">
                                Assignees
                            </p>

                            {issue.assignees.length > 0 ? (
                                <div className="flex flex-wrap gap-3">
                                    {issue.assignees.map((assignee) => (
                                        <div
                                            key={assignee.login}
                                            className="flex items-center gap-2 text-sm text-gray-300"
                                        >
                                            {assignee.avatar_url ? (
                                                <img
                                                    src={assignee.avatar_url}
                                                    alt=""
                                                    className="h-7 w-7 rounded-full"
                                                />
                                            ) : (
                                                <GitBranch size={17} />
                                            )}
                                            {assignee.login}
                                        </div>
                                    ))}
                                </div>
                            ) : (
                                <p className="text-sm text-gray-500">
                                    Unassigned
                                </p>
                            )}
                        </div>
                    </div>
                )}

                {issue.externalUrl && (
                    <a
                        href={issue.externalUrl}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="mt-6 flex w-full items-center justify-center gap-2 rounded-xl border border-purple-500/30 bg-purple-500/10 px-5 py-3 text-sm font-semibold text-purple-300 transition hover:bg-purple-500/20"
                    >
                        Open on GitHub
                        <ExternalLink size={16} />
                    </a>
                )}

                <button
                    onClick={onClose}
                    className="mt-4 w-full rounded-xl bg-gradient-to-r from-purple-600 to-blue-600 px-5 py-3 text-sm font-semibold text-white transition hover:opacity-90"
                >
                    Close Details
                </button>
            </div>
        </div>
    );
}

const fetchIssuesData = async () => {
    const response = await api.get("/issues");

    if (!response.data?.success) {
        throw new Error(
            response.data?.error?.message ||
            "Unable to retrieve issues."
        );
    }

    return response.data.data;
};

const getIssuesErrorMessage = (err) =>
    err.response?.data?.error?.message ||
    err.message ||
    "Unable to load issues. Please try again.";

function Issues() {
    const [dashboard, setDashboard] = useState(null);
    const [loading, setLoading] = useState(true);
    const [refreshing, setRefreshing] = useState(false);
    const [error, setError] = useState("");
    const [search, setSearch] = useState("");
    const [activeFilter, setActiveFilter] = useState("All");
    const [selectedIssue, setSelectedIssue] = useState(null);

    const fetchIssues = useCallback(async () => {
        try {
            const data = await fetchIssuesData();
            setDashboard(data);
        } catch (err) {
            console.error("Issues API error:", err);
            setError(getIssuesErrorMessage(err));
        } finally {
            setLoading(false);
            setRefreshing(false);
        }
    }, []);

    useEffect(() => {
        const loadInitialIssues = async () => {
            try {
                const data = await fetchIssuesData();
                setDashboard(data);
            } catch (err) {
                console.error("Issues API error:", err);
                setError(getIssuesErrorMessage(err));
            } finally {
                setLoading(false);
            }
        };

        loadInitialIssues();
    }, []);

    const allIssues = useMemo(() => {
        if (!dashboard) return [];

        const findings = (dashboard.findings || []).map(normalizeFinding);
        const githubIssues = (dashboard.github_issues || []).map(
            normalizeGitHubIssue
        );

        return [...findings, ...githubIssues].sort(
            (a, b) =>
                new Date(b.reported || 0).getTime() -
                new Date(a.reported || 0).getTime()
        );
    }, [dashboard]);

    const filteredIssues = useMemo(() => {
        return allIssues.filter((issue) => {
            const query = search.toLowerCase();

            const matchesSearch =
                issue.title.toLowerCase().includes(query) ||
                issue.repo.toLowerCase().includes(query) ||
                issue.id.toLowerCase().includes(query) ||
                (issue.description || "").toLowerCase().includes(query);

            let matchesFilter = true;

            if (activeFilter === "Open") {
                matchesFilter = issue.status === "open";
            } else if (activeFilter === "Closed") {
                matchesFilter = issue.status === "closed";
            } else if (activeFilter === "High") {
                matchesFilter = issue.severity === "high";
            } else if (activeFilter === "Medium") {
                matchesFilter = issue.severity === "medium";
            } else if (activeFilter === "Low") {
                matchesFilter = issue.severity === "low";
            } else if (activeFilter === "AI Findings") {
                matchesFilter = issue.source === "AI";
            } else if (activeFilter === "GitHub Issues") {
                matchesFilter = issue.source === "GitHub";
            }

            return matchesSearch && matchesFilter;
        });
    }, [allIssues, search, activeFilter]);

    const summary = dashboard?.summary || {};

    const stats = [
        {
            label: "Total Issues",
            value: summary.total ?? allIssues.length,
            icon: Bug,
            color: "text-purple-400",
            bg: "bg-purple-500/10",
            detail: "Across all connected repositories",
            filter: "All",
        },
        {
            label: "AI Findings",
            value: summary.ai_findings ?? 0,
            icon: Sparkles,
            color: "text-orange-400",
            bg: "bg-orange-500/10",
            detail: "Detected by CodeVanta analysis",
            filter: "AI Findings",
        },
        {
            label: "GitHub Issues",
            value: summary.github_issues ?? 0,
            icon: GitBranch,
            color: "text-blue-400",
            bg: "bg-blue-500/10",
            detail: "Fetched from GitHub",
            filter: "GitHub Issues",
        },
        {
            label: "Open Issues",
            value:
                (summary.open_ai_findings ?? 0) +
                (summary.open_github_issues ?? 0),
            icon: Clock,
            color: "text-red-400",
            bg: "bg-red-500/10",
            detail: "Currently open",
            filter: "Open",
        },
    ];

    const filters = [
        "All",
        "Open",
        "Closed",
        "High",
        "Medium",
        "Low",
        "AI Findings",
        "GitHub Issues",
    ];

    return (
        <AppLayout>
            <div className="w-full text-white">
                <div className="mx-auto max-w-[1500px]">
                    {/* Header */}
                    <div className="mb-9 flex flex-col gap-5 md:flex-row md:items-center md:justify-between">
                        <div>
                            <div className="mb-2 flex items-center gap-2 text-sm text-purple-400">
                                <Sparkles size={15} />
                                <span>Code Intelligence Center</span>
                            </div>

                            <h1 className="text-3xl font-bold tracking-tight md:text-4xl">
                                Issues
                            </h1>

                            <p className="mt-2 text-gray-400">
                                Track AI findings and GitHub issues across your repositories.
                            </p>
                        </div>

                        <button
                            onClick={() => {
                                setRefreshing(true);
                                setError("");
                                fetchIssues();
                            }}
                            disabled={loading || refreshing}
                            className="flex items-center justify-center gap-2 rounded-xl border border-purple-500/30 bg-purple-500/10 px-4 py-3 text-purple-300 transition hover:bg-purple-500/20 disabled:cursor-not-allowed disabled:opacity-50"
                        >
                            <RefreshCw
                                size={17}
                                className={refreshing ? "animate-spin" : ""}
                            />
                            {refreshing ? "Refreshing..." : "Refresh Issues"}
                        </button>
                    </div>

                    {/* Error */}
                    {error && (
                        <div className="mb-6 flex flex-col gap-3 rounded-xl border border-red-500/20 bg-red-500/10 p-4 sm:flex-row sm:items-center sm:justify-between">
                            <div className="flex items-center gap-3 text-sm text-red-300">
                                <AlertCircle size={19} className="shrink-0" />
                                {error}
                            </div>

                            <button
                                onClick={() => {
                                    setLoading(true);
                                    setError("");
                                    fetchIssues();
                                }}
                                className="text-sm font-semibold text-red-300 hover:text-white"
                            >
                                Try again
                            </button>
                        </div>
                    )}

                    {/* Statistics */}
                    <div className="mb-9 grid grid-cols-1 gap-5 sm:grid-cols-2 xl:grid-cols-4">
                        {stats.map((stat) => {
                            const Icon = stat.icon;
                            const isActive = activeFilter === stat.filter;

                            return (
                                <button
                                    type="button"
                                    key={stat.label}
                                    onClick={() => setActiveFilter(stat.filter)}
                                    aria-pressed={isActive}
                                    className={`rounded-2xl border bg-[#111126] p-5 text-left transition hover:border-purple-500/50 hover:bg-[#17152f] ${isActive
                                        ? "border-purple-500/60 shadow-lg shadow-purple-900/20"
                                        : "border-purple-500/15"
                                        }`}
                                >
                                    <div className="mb-5 flex items-center justify-between">
                                        <span className="text-sm text-gray-400">
                                            {stat.label}
                                        </span>

                                        <div className={`rounded-xl p-2.5 ${stat.bg}`}>
                                            <Icon size={19} className={stat.color} />
                                        </div>
                                    </div>

                                    <h2 className="mb-2 text-3xl font-bold">
                                        {loading ? "—" : stat.value}
                                    </h2>

                                    <p className="text-xs text-gray-500">
                                        {stat.detail}
                                    </p>
                                </button>
                            );
                        })}
                    </div>

                    {/* Issues panel */}
                    <div className="overflow-hidden rounded-2xl border border-purple-500/15 bg-[#111126]">
                        <div className="border-b border-purple-500/10 p-5 md:p-6">
                            <div className="flex flex-col gap-5 lg:flex-row lg:items-center lg:justify-between">
                                <div>
                                    <h2 className="text-xl font-semibold">
                                        All Issues
                                    </h2>
                                    <p className="mt-1 text-sm text-gray-500">
                                        Live findings and GitHub issue records
                                    </p>
                                </div>

                                <div className="relative w-full lg:w-80">
                                    <Search
                                        size={18}
                                        className="absolute left-4 top-1/2 -translate-y-1/2 text-gray-500"
                                    />

                                    <input
                                        type="text"
                                        value={search}
                                        onChange={(e) => setSearch(e.target.value)}
                                        placeholder="Search issues or repositories..."
                                        className="w-full rounded-xl border border-purple-500/20 bg-[#09091B] py-3 pl-11 pr-4 text-sm text-white outline-none transition focus:border-purple-400/60"
                                    />
                                </div>
                            </div>

                            {/* Filters */}
                            <div className="mt-6 flex flex-wrap items-center gap-2">
                                <div className="mr-2 flex items-center gap-2 text-sm text-gray-400">
                                    <Filter size={15} />
                                    Filter:
                                </div>

                                {filters.map((filter) => (
                                    <button
                                        key={filter}
                                        onClick={() => setActiveFilter(filter)}
                                        aria-pressed={activeFilter === filter}
                                        className={`rounded-lg px-4 py-2 text-sm transition ${activeFilter === filter
                                            ? "bg-purple-600 text-white shadow-lg shadow-purple-900/30"
                                            : "bg-[#1A1A32] text-gray-400 hover:bg-[#252541] hover:text-white"
                                            }`}
                                    >
                                        {filter}
                                    </button>
                                ))}
                            </div>
                        </div>

                        {/* Issue list */}
                        <div className="divide-y divide-purple-500/10">
                            {loading ? (
                                <div className="py-20 text-center">
                                    <RefreshCw
                                        size={30}
                                        className="mx-auto mb-4 animate-spin text-purple-400"
                                    />
                                    <p className="text-sm text-gray-400">
                                        Loading issues from CodeVanta...
                                    </p>
                                </div>
                            ) : filteredIssues.length > 0 ? (
                                filteredIssues.map((issue) => (
                                    <button
                                        type="button"
                                        key={issue.id}
                                        onClick={() => setSelectedIssue(issue)}
                                        className="block w-full p-5 text-left transition hover:bg-purple-500/[0.08] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-purple-400 md:p-6"
                                    >
                                        <div className="flex flex-col gap-4 lg:flex-row lg:items-center lg:justify-between">
                                            <div className="flex gap-4">
                                                <div className="mt-1 shrink-0">
                                                    {issue.severity === "high" ? (
                                                        <AlertTriangle className="text-orange-400" size={21} />
                                                    ) : (
                                                        <AlertCircle className="text-purple-400" size={21} />
                                                    )}
                                                </div>

                                                <div className="min-w-0">
                                                    <div className="mb-2 flex flex-wrap items-center gap-2">
                                                        <span className="text-xs font-medium text-purple-400">
                                                            {issue.source === "GitHub"
                                                                ? `#${issue.number}`
                                                                : issue.id}
                                                        </span>

                                                        <span className="text-gray-600">•</span>

                                                        <span className="flex items-center gap-1 text-xs text-gray-400">
                                                            <GitBranch size={13} />
                                                            {issue.repo}
                                                        </span>

                                                        <span className={`rounded-md px-2 py-1 text-[10px] font-semibold ${issue.source === "AI"
                                                            ? "bg-purple-500/10 text-purple-300"
                                                            : "bg-gray-500/10 text-gray-300"
                                                            }`}>
                                                            {issue.source === "AI" ? "AI Finding" : "GitHub Issue"}
                                                        </span>
                                                    </div>

                                                    <h3 className="mb-2 font-semibold text-white">
                                                        {issue.title}
                                                    </h3>

                                                    <p className="line-clamp-2 max-w-3xl break-words text-sm leading-relaxed text-gray-400">
                                                        {issue.description}
                                                    </p>

                                                    <div className="mt-4 flex flex-wrap items-center gap-2">
                                                        {issue.severity && (
                                                            <span className={`rounded-md border px-2.5 py-1 text-xs ${severityStyles[issue.severity] || severityStyles.info
                                                                }`}>
                                                                {issue.severity.toUpperCase()}
                                                            </span>
                                                        )}

                                                        <span className={`rounded-md px-2.5 py-1 text-xs ${statusStyles[issue.status] || "bg-purple-500/10 text-purple-300"
                                                            }`}>
                                                            {issue.status}
                                                        </span>

                                                        <span className="rounded-md bg-[#202039] px-2.5 py-1 text-xs text-gray-400">
                                                            {issue.type}
                                                        </span>

                                                        {issue.labels.slice(0, 3).map((label) => (
                                                            <span
                                                                key={label}
                                                                className="rounded-md bg-[#252541] px-2.5 py-1 text-xs text-gray-400"
                                                            >
                                                                {label}
                                                            </span>
                                                        ))}
                                                    </div>
                                                </div>
                                            </div>

                                            <div className="flex shrink-0 items-center justify-between gap-5 lg:min-w-[160px] lg:justify-end">
                                                <div className="text-right">
                                                    <p className="mb-2 text-xs text-gray-500">
                                                        {issue.time}
                                                    </p>

                                                    <p className="text-xs text-gray-400">
                                                        {issue.source === "GitHub"
                                                            ? `${issue.comments} comments`
                                                            : issue.filePath
                                                                ? "Code finding"
                                                                : "AI analysis"}
                                                    </p>
                                                </div>

                                                <ArrowUpRight
                                                    size={18}
                                                    className="text-gray-500"
                                                />
                                            </div>
                                        </div>
                                    </button>
                                ))
                            ) : (
                                <div className="py-16 text-center">
                                    <Bug
                                        size={35}
                                        className="mx-auto mb-4 text-purple-400"
                                    />

                                    <h3 className="text-lg font-semibold">
                                        {allIssues.length === 0
                                            ? "No issues available yet"
                                            : "No issues found"}
                                    </h3>

                                    <p className="mt-2 text-sm text-gray-500">
                                        {allIssues.length === 0
                                            ? "GitHub Issues and CodeVanta AI findings will appear here when available."
                                            : "Try changing your search or filter."}
                                    </p>

                                    <button
                                        onClick={() => {
                                            setSearch("");
                                            setActiveFilter("All");
                                        }}
                                        className="mt-5 text-sm text-purple-400 hover:text-purple-300"
                                    >
                                        Clear filters
                                    </button>
                                </div>
                            )}
                        </div>

                        <div className="border-t border-purple-500/10 px-6 py-4 text-xs text-gray-500">
                            Showing {filteredIssues.length} of {allIssues.length} issues
                        </div>
                    </div>

                    {/* Bottom note */}
                    <div className="mt-6 flex items-center gap-2 text-xs text-gray-500">
                        <Sparkles size={14} className="text-purple-400" />
                        <span>
                            Live data from CodeVanta analysis and connected GitHub repositories.
                        </span>
                    </div>
                </div>

                <IssueDetails
                    issue={selectedIssue}
                    onClose={() => setSelectedIssue(null)}
                />
            </div>
        </AppLayout>
    );
}

export default Issues;
