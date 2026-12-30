
import { useMemo, useState } from "react";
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
    CheckCircle2,
    GitCommitHorizontal,
} from "lucide-react";

const PULL_REQUESTS = [
    {
        id: "#PR-024",
        title: "Add missing value handling to prediction pipeline",
        repo: "EdgeGen",
        author: "Swa",
        source: "feature/missing-value-fix",
        target: "main",
        status: "Open",
        time: "18 minutes ago",
        updatedAt: 5,
        reviews: "1 of 2 approvals",
        description:
            "Introduces validation and handling for missing values in the prediction pipeline.",
        additions: 128,
        deletions: 32,
        changedFiles: 5,
    },
    {
        id: "#PR-023",
        title: "Improve dashboard loading performance",
        repo: "Sarvya",
        author: "Swa",
        source: "feature/dashboard-optimization",
        target: "main",
        status: "In Review",
        time: "2 hours ago",
        updatedAt: 4,
        reviews: "2 of 2 approvals",
        description:
            "Optimizes API requests and reduces unnecessary database calls.",
        additions: 85,
        deletions: 21,
        changedFiles: 4,
    },
    {
        id: "#PR-022",
        title: "Add automated deployment workflow",
        repo: "GenOps",
        author: "Swa",
        source: "feature/deployment-workflow",
        target: "main",
        status: "Merged",
        time: "Yesterday",
        updatedAt: 3,
        reviews: "Approved",
        description:
            "Adds automated deployment steps and workflow validation.",
        additions: 210,
        deletions: 45,
        changedFiles: 8,
    },
    {
        id: "#PR-021",
        title: "Fix email classification edge cases",
        repo: "AI-Email-Classifier",
        author: "Swa",
        source: "fix/classification-logic",
        target: "main",
        status: "Closed",
        time: "2 days ago",
        updatedAt: 2,
        reviews: "Closed without merge",
        description:
            "Addresses incorrect classification for certain email categories.",
        additions: 42,
        deletions: 18,
        changedFiles: 3,
    },
    {
        id: "#PR-020",
        title: "Add model evaluation metrics",
        repo: "EdgeGen",
        author: "Swa",
        source: "feature/evaluation-metrics",
        target: "develop",
        status: "Open",
        time: "3 days ago",
        updatedAt: 1,
        reviews: "Awaiting review",
        description:
            "Adds model evaluation metrics and reporting utilities.",
        additions: 156,
        deletions: 27,
        changedFiles: 6,
    },
];

function PullRequests() {
    const [search, setSearch] = useState("");
    const [activeFilter, setActiveFilter] = useState("All");
    const [selectedRepo, setSelectedRepo] = useState("All");
    const [sortOrder, setSortOrder] = useState("newest");
    const [selectedPR, setSelectedPR] = useState(null);

    const filters = ["All", "Open", "In Review", "Merged", "Closed"];

    const repositories = [
        "All",
        ...new Set(PULL_REQUESTS.map((pr) => pr.repo)),
    ];

    const filteredRequests = useMemo(() => {
        const query = search.trim().toLowerCase();

        return PULL_REQUESTS
            .filter((pr) => {
                const searchableText = [
                    pr.id,
                    pr.title,
                    pr.repo,
                    pr.author,
                    pr.source,
                    pr.target,
                    pr.description,
                ]
                    .join(" ")
                    .toLowerCase();

                const matchesSearch = searchableText.includes(query);
                const matchesStatus =
                    activeFilter === "All" || pr.status === activeFilter;
                const matchesRepo =
                    selectedRepo === "All" || pr.repo === selectedRepo;

                return matchesSearch && matchesStatus && matchesRepo;
            })
            .sort((a, b) =>
                sortOrder === "newest"
                    ? b.updatedAt - a.updatedAt
                    : a.updatedAt - b.updatedAt
            );
    }, [search, activeFilter, selectedRepo, sortOrder]);

    const stats = [
        {
            label: "Total Requests",
            value: PULL_REQUESTS.length,
            icon: GitPullRequest,
            color: "text-purple-400",
            bg: "bg-purple-500/10",
            detail: "Across all repositories",
            filter: "All",
        },
        {
            label: "Open",
            value: PULL_REQUESTS.filter((pr) => pr.status === "Open").length,
            icon: CircleDot,
            color: "text-blue-400",
            bg: "bg-blue-500/10",
            detail: "Awaiting action",
            filter: "Open",
        },
        {
            label: "In Review",
            value: PULL_REQUESTS.filter((pr) => pr.status === "In Review").length,
            icon: Clock,
            color: "text-yellow-400",
            bg: "bg-yellow-500/10",
            detail: "Under code review",
            filter: "In Review",
        },
        {
            label: "Merged",
            value: PULL_REQUESTS.filter((pr) => pr.status === "Merged").length,
            icon: GitMerge,
            color: "text-emerald-400",
            bg: "bg-emerald-500/10",
            detail: "Successfully integrated",
            filter: "Merged",
        },
    ];

    const statusStyles = {
        Open: "bg-blue-500/10 text-blue-400 border-blue-500/20",
        "In Review": "bg-yellow-500/10 text-yellow-400 border-yellow-500/20",
        Merged: "bg-emerald-500/10 text-emerald-400 border-emerald-500/20",
        Closed: "bg-red-500/10 text-red-400 border-red-500/20",
    };

    const statusIcons = {
        Open: CircleDot,
        "In Review": Clock,
        Merged: GitMerge,
        Closed: XCircle,
    };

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

                        <div className="flex items-center gap-2 px-4 py-3 rounded-xl bg-purple-500/10 border border-purple-500/20 text-purple-300 text-sm w-fit">
                            <GitPullRequest size={17} />
                            Pull Request Center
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
                                    className={`text-left bg-[#111126] border rounded-2xl p-5 transition hover:border-purple-500/50 hover:bg-[#17152f] ${isActive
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
                                        {stat.value}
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
                                        Track changes, approvals and merge activity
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

                                {filters.map((filter) => (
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
                                        <option value="newest">Newest first</option>
                                        <option value="oldest">Oldest first</option>
                                    </select>
                                </div>

                                {(search || activeFilter !== "All" || selectedRepo !== "All") && (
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

                        {/* Request List */}
                        <div className="divide-y divide-purple-500/10">
                            {filteredRequests.length > 0 ? (
                                filteredRequests.map((pr) => {
                                    const StatusIcon = statusIcons[pr.status];

                                    return (
                                        <button
                                            type="button"
                                            key={pr.id}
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
                                                                {pr.id}
                                                            </span>

                                                            <span className="text-gray-600">•</span>

                                                            <span className="text-xs text-gray-400">
                                                                {pr.repo}
                                                            </span>
                                                        </div>

                                                        <h3 className="font-semibold text-white mb-2">
                                                            {pr.title}
                                                        </h3>

                                                        <p className="text-sm text-gray-400 leading-relaxed max-w-3xl">
                                                            {pr.description}
                                                        </p>

                                                        {/* Branch Information */}
                                                        <div className="flex flex-wrap items-center gap-2 mt-4">
                                                            <span className="flex items-center gap-2 text-xs bg-[#202039] text-gray-300 px-3 py-2 rounded-lg max-w-full break-all">
                                                                <GitBranch size={13} className="text-purple-400 shrink-0" />
                                                                {pr.source}
                                                            </span>

                                                            <span className="text-gray-500 text-xs">→</span>

                                                            <span className="text-xs bg-[#202039] text-gray-300 px-3 py-2 rounded-lg">
                                                                {pr.target}
                                                            </span>
                                                        </div>

                                                        {/* Status and Reviews */}
                                                        <div className="flex flex-wrap items-center gap-3 mt-4">
                                                            <span className={`flex items-center gap-1.5 text-xs px-2.5 py-1.5 rounded-md border ${statusStyles[pr.status]}`}>
                                                                <StatusIcon size={13} />
                                                                {pr.status}
                                                            </span>

                                                            <span className="text-xs text-gray-500">
                                                                {pr.reviews}
                                                            </span>
                                                        </div>
                                                    </div>
                                                </div>

                                                {/* Author and Time */}
                                                <div className="flex items-center justify-between xl:justify-end gap-5 xl:min-w-[170px] xl:pt-2">
                                                    <div className="text-right">
                                                        <p className="text-xs text-gray-500 mb-2">
                                                            {pr.time}
                                                        </p>

                                                        <div className="flex items-center justify-end gap-2">
                                                            <div className="w-7 h-7 rounded-full bg-gradient-to-br from-purple-500 to-blue-600 flex items-center justify-center text-xs font-semibold">
                                                                {pr.author}
                                                            </div>

                                                            <span className="text-xs text-gray-400">
                                                                Author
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
                                        No pull requests found
                                    </h3>

                                    <p className="text-sm text-gray-500 mt-2">
                                        Try changing your search or filter.
                                    </p>

                                    <button
                                        type="button"
                                        onClick={clearFilters}
                                        className="mt-5 text-purple-400 text-sm hover:text-purple-300"
                                    >
                                        Clear filters
                                    </button>
                                </div>
                            )}
                        </div>

                        {/* Footer */}
                        <div className="px-6 py-4 border-t border-purple-500/10 text-xs text-gray-500">
                            Showing {filteredRequests.length} of {PULL_REQUESTS.length} pull requests
                        </div>
                    </div>

                    {/* Sample Data Notice */}
                    <div className="mt-6 flex items-start gap-2 text-xs text-gray-500">
                        <Sparkles size={14} className="text-purple-400 shrink-0 mt-0.5" />
                        <span>
                            Pull request data is currently sample data.
                            Live GitHub integration will be connected when the backend API is ready.
                        </span>
                    </div>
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
                                    {selectedPR.id}
                                </div>

                                <h2
                                    id="pr-modal-title"
                                    className="text-xl md:text-2xl font-bold text-white"
                                >
                                    {selectedPR.title}
                                </h2>

                                <p className="text-sm text-gray-400 mt-2">
                                    {selectedPR.repo}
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
                                    const StatusIcon = statusIcons[selectedPR.status];

                                    return (
                                        <span className={`inline-flex items-center gap-2 text-sm px-3 py-2 rounded-lg border ${statusStyles[selectedPR.status]}`}>
                                            <StatusIcon size={15} />
                                            {selectedPR.status}
                                        </span>
                                    );
                                })()}
                            </div>

                            {/* Description */}
                            <div>
                                <h3 className="text-sm font-semibold text-white mb-2">
                                    Description
                                </h3>

                                <p className="text-sm text-gray-400 leading-relaxed">
                                    {selectedPR.description}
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
                                            {selectedPR.source}
                                        </div>
                                    </div>

                                    <span className="text-gray-500 text-center">→</span>

                                    <div className="flex-1 bg-[#202039] border border-purple-500/10 rounded-xl p-4">
                                        <p className="text-xs text-gray-500 mb-2">
                                            Target branch
                                        </p>

                                        <div className="flex items-center gap-2 text-sm text-purple-300">
                                            <GitBranch size={15} />
                                            {selectedPR.target}
                                        </div>
                                    </div>
                                </div>
                            </div>

                            {/* Review Information */}
                            <div>
                                <h3 className="text-sm font-semibold text-white mb-3">
                                    Review Information
                                </h3>

                                <div className="bg-[#202039] rounded-xl p-4 flex items-center justify-between gap-3">
                                    <span className="text-sm text-gray-400">
                                        Approval status
                                    </span>

                                    <span className="text-sm text-purple-300">
                                        {selectedPR.reviews}
                                    </span>
                                </div>
                            </div>

                            {/* Code Statistics */}
                            <div>
                                <h3 className="text-sm font-semibold text-white mb-3">
                                    Code Changes
                                </h3>

                                <div className="grid grid-cols-3 gap-3">
                                    <div className="bg-[#202039] rounded-xl p-3 sm:p-4">
                                        <GitCommitHorizontal size={17} className="text-purple-400 mb-2" />
                                        <p className="text-lg font-bold text-white">
                                            {selectedPR.changedFiles}
                                        </p>
                                        <p className="text-xs text-gray-500">
                                            Files changed
                                        </p>
                                    </div>

                                    <div className="bg-[#202039] rounded-xl p-3 sm:p-4">
                                        <p className="text-lg font-bold text-emerald-400">
                                            +{selectedPR.additions}
                                        </p>
                                        <p className="text-xs text-gray-500">
                                            Additions
                                        </p>
                                    </div>

                                    <div className="bg-[#202039] rounded-xl p-3 sm:p-4">
                                        <p className="text-lg font-bold text-red-400">
                                            -{selectedPR.deletions}
                                        </p>
                                        <p className="text-xs text-gray-500">
                                            Deletions
                                        </p>
                                    </div>
                                </div>
                            </div>

                            {/* Author and Activity */}
                            <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                                <div className="bg-[#202039] rounded-xl p-4">
                                    <p className="text-xs text-gray-500 mb-3">
                                        Created by
                                    </p>

                                    <div className="flex items-center gap-3">
                                        <div className="w-9 h-9 rounded-full bg-gradient-to-br from-purple-500 to-blue-600 flex items-center justify-center text-sm font-semibold">
                                            {selectedPR.author}
                                        </div>

                                        <span className="text-sm text-white">
                                            {selectedPR.author}
                                        </span>
                                    </div>
                                </div>

                                <div className="bg-[#202039] rounded-xl p-4">
                                    <p className="text-xs text-gray-500 mb-3">
                                        Last activity
                                    </p>

                                    <div className="flex items-center gap-2 text-sm text-gray-300">
                                        <Clock size={16} className="text-purple-400" />
                                        {selectedPR.time}
                                    </div>
                                </div>
                            </div>
                        </div>

                        {/* Modal Footer */}
                        <div className="flex justify-end p-5 border-t border-purple-500/15">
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
