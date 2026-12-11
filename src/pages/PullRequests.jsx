
import { useState } from "react";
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
} from "lucide-react";

const PULL_REQUESTS = [
    {
        id: "#PR-024",
        title: "Add missing value handling to prediction pipeline",
        repo: "EdgeGen",
        author: "PS",
        source: "feature/missing-value-fix",
        target: "main",
        status: "Open",
        time: "18 minutes ago",
        reviews: "1 of 2 approvals",
        description: "Introduces validation and handling for missing values in the prediction pipeline.",
    },
    {
        id: "#PR-023",
        title: "Improve dashboard loading performance",
        repo: "Sarvya",
        author: "AS",
        source: "feature/dashboard-optimization",
        target: "main",
        status: "In Review",
        time: "2 hours ago",
        reviews: "2 of 2 approvals",
        description: "Optimizes API requests and reduces unnecessary database calls.",
    },
    {
        id: "#PR-022",
        title: "Add automated deployment workflow",
        repo: "GenOps",
        author: "RK",
        source: "feature/deployment-workflow",
        target: "main",
        status: "Merged",
        time: "Yesterday",
        reviews: "Approved",
        description: "Adds automated deployment steps and workflow validation.",
    },
    {
        id: "#PR-021",
        title: "Fix email classification edge cases",
        repo: "AI-Email-Classifier",
        author: "PS",
        source: "fix/classification-logic",
        target: "main",
        status: "Closed",
        time: "2 days ago",
        reviews: "Closed without merge",
        description: "Addresses incorrect classification for certain email categories.",
    },
    {
        id: "#PR-020",
        title: "Add model evaluation metrics",
        repo: "EdgeGen",
        author: "AS",
        source: "feature/evaluation-metrics",
        target: "develop",
        status: "Open",
        time: "3 days ago",
        reviews: "Awaiting review",
        description: "Adds model evaluation metrics and reporting utilities.",
    },
];

function PullRequests() {
    const [search, setSearch] = useState("");
    const [activeFilter, setActiveFilter] = useState("All");

    const filters = ["All", "Open", "In Review", "Merged", "Closed"];

    const filteredRequests = PULL_REQUESTS.filter((pr) => {
        const matchesSearch =
            pr.title.toLowerCase().includes(search.toLowerCase()) ||
            pr.repo.toLowerCase().includes(search.toLowerCase()) ||
            pr.id.toLowerCase().includes(search.toLowerCase());

        const matchesFilter =
            activeFilter === "All" || pr.status === activeFilter;

        return matchesSearch && matchesFilter;
    });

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

                        <div className="flex items-center gap-2 px-4 py-3 rounded-xl bg-purple-500/10 border border-purple-500/20 text-purple-300 text-sm">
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

                                <div className="relative w-full lg:w-80">
                                    <Search
                                        size={18}
                                        className="absolute left-4 top-1/2 -translate-y-1/2 text-gray-500"
                                    />

                                    <input
                                        value={search}
                                        onChange={(e) => setSearch(e.target.value)}
                                        placeholder="Search pull requests..."
                                        className="w-full bg-[#09091B] border border-purple-500/20 rounded-xl py-3 pl-11 pr-4 text-sm text-white outline-none focus:border-purple-400/60 transition"
                                    />
                                </div>
                            </div>

                            {/* Filters */}
                            <div className="flex flex-wrap items-center gap-2 mt-6">
                                <div className="flex items-center gap-2 text-gray-400 text-sm mr-2">
                                    <Filter size={15} />
                                    Filter:
                                </div>

                                {filters.map((filter) => (
                                    <button
                                        key={filter}
                                        onClick={() => setActiveFilter(filter)}
                                        className={`px-4 py-2 rounded-lg text-sm transition ${activeFilter === filter
                                                ? "bg-purple-600 text-white shadow-lg shadow-purple-900/30"
                                                : "bg-[#1A1A32] text-gray-400 hover:text-white hover:bg-[#252541]"
                                            }`}
                                    >
                                        {filter}
                                    </button>
                                ))}
                            </div>
                        </div>

                        {/* Request List */}
                        <div className="divide-y divide-purple-500/10">
                            {filteredRequests.length > 0 ? (
                                filteredRequests.map((pr) => {
                                    const StatusIcon = statusIcons[pr.status];

                                    return (
                                        <div
                                            key={pr.id}
                                            className="p-5 md:p-6 hover:bg-purple-500/[0.04] transition"
                                        >
                                            <div className="flex flex-col xl:flex-row xl:items-start xl:justify-between gap-5">

                                                <div className="flex gap-4">
                                                    <div className="mt-1">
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

                                                        <div className="flex flex-wrap items-center gap-2 mt-4">
                                                            <span className="flex items-center gap-2 text-xs bg-[#202039] text-gray-300 px-3 py-2 rounded-lg">
                                                                <GitBranch size={13} className="text-purple-400" />
                                                                {pr.source}
                                                            </span>

                                                            <span className="text-gray-500 text-xs">→</span>

                                                            <span className="text-xs bg-[#202039] text-gray-300 px-3 py-2 rounded-lg">
                                                                {pr.target}
                                                            </span>
                                                        </div>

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

                                                    <ArrowUpRight size={18} className="text-gray-500" />
                                                </div>
                                            </div>
                                        </div>
                                    );
                                })
                            ) : (
                                <div className="py-16 text-center">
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
                                        onClick={() => {
                                            setSearch("");
                                            setActiveFilter("All");
                                        }}
                                        className="mt-5 text-purple-400 text-sm hover:text-purple-300"
                                    >
                                        Clear filters
                                    </button>
                                </div>
                            )}
                        </div>

                        <div className="px-6 py-4 border-t border-purple-500/10 text-xs text-gray-500">
                            Showing {filteredRequests.length} of {PULL_REQUESTS.length} pull requests
                        </div>
                    </div>

                    {/* Footer */}
                    <div className="mt-6 flex items-center gap-2 text-xs text-gray-500">
                        <Sparkles size={14} className="text-purple-400" />
                        Pull request data is currently sample data. GitHub integration will be connected later.
                    </div>

                </div>
            </div>
        </AppLayout>
    );
}

export default PullRequests;
