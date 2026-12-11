
import { useState } from "react";
import AppLayout from "../components/AppLayout";
import {
    Search,
    AlertCircle,
    AlertTriangle,
    Bug,
    CheckCircle2,
    Clock,
    GitBranch,
    Filter,
    ArrowUpRight,
    ShieldAlert,
    Sparkles,
    X,
} from "lucide-react";

const ISSUES = [
    {
        id: "#RP-104",
        title: "Model prediction fails with missing input values",
        repo: "EdgeGen",
        description: "The prediction pipeline throws an error when the input dataset contains missing values.",
        severity: "Critical",
        status: "Open",
        type: "Bug",
        time: "12 minutes ago",
        assignee: "PS",
        color: "purple",
    },
    {
        id: "#RP-103",
        title: "Unoptimized database query in user dashboard",
        repo: "Sarvya",
        description: "Multiple database calls are slowing down the dashboard loading process.",
        severity: "High",
        status: "In Progress",
        type: "Performance",
        time: "1 hour ago",
        assignee: "AS",
        color: "blue",
    },
    {
        id: "#RP-102",
        title: "Missing error handling in deployment script",
        repo: "GenOps",
        description: "Deployment failures are not properly captured or reported.",
        severity: "Medium",
        status: "Open",
        type: "Code Quality",
        time: "3 hours ago",
        assignee: "RK",
        color: "cyan",
    },
    {
        id: "#RP-101",
        title: "Email classification returns incorrect category",
        repo: "AI-Email-Classifier",
        description: "Some promotional emails are incorrectly classified as primary.",
        severity: "High",
        status: "Resolved",
        type: "Bug",
        time: "Yesterday",
        assignee: "PS",
        color: "green",
    },
    {
        id: "#RP-100",
        title: "Unused variables detected in prediction module",
        repo: "EdgeGen",
        description: "Several unused variables were detected during static code analysis.",
        severity: "Low",
        status: "Open",
        type: "Code Quality",
        time: "Yesterday",
        assignee: "AS",
        color: "purple",
    },
];

const severityStyles = {
    Critical: "bg-red-500/10 text-red-400 border-red-500/20",
    High: "bg-orange-500/10 text-orange-400 border-orange-500/20",
    Medium: "bg-yellow-500/10 text-yellow-400 border-yellow-500/20",
    Low: "bg-blue-500/10 text-blue-400 border-blue-500/20",
};

const statusStyles = {
    Open: "bg-red-500/10 text-red-400",
    "In Progress": "bg-purple-500/10 text-purple-300",
    Resolved: "bg-emerald-500/10 text-emerald-400",
};

function IssueDetails({ issue, onClose }) {
    if (!issue) return null;

    const SeverityIcon =
        issue.severity === "Critical" ? ShieldAlert : AlertCircle;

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
                className="w-full max-w-2xl rounded-2xl border border-purple-500/30 bg-gradient-to-br from-[#171333] to-[#080817] p-6 shadow-[0_0_50px_rgba(139,92,246,0.2)] sm:p-8"
            >
                <div className="flex items-start justify-between gap-4">
                    <div>
                        <span className="text-sm font-semibold text-purple-400">
                            {issue.id}
                        </span>

                        <h2
                            id="issue-modal-title"
                            className="mt-2 text-xl font-bold sm:text-2xl"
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

                <p className="mt-5 text-sm leading-relaxed text-gray-400">
                    {issue.description}
                </p>

                <div className="mt-6 flex flex-wrap gap-2">
                    <span className={`flex items-center gap-2 rounded-lg border px-3 py-2 text-xs font-semibold ${severityStyles[issue.severity]}`}>
                        <SeverityIcon size={14} />
                        {issue.severity} Severity
                    </span>

                    <span className={`rounded-lg px-3 py-2 text-xs font-semibold ${statusStyles[issue.status]}`}>
                        {issue.status}
                    </span>

                    <span className="rounded-lg bg-[#252541] px-3 py-2 text-xs text-gray-300">
                        {issue.type}
                    </span>
                </div>

                <div className="mt-7 grid grid-cols-1 gap-4 sm:grid-cols-2">
                    <div className="rounded-xl border border-purple-500/15 bg-[#0d0c25] p-4">
                        <p className="text-xs text-gray-500">Repository</p>
                        <p className="mt-2 flex items-center gap-2 font-semibold">
                            <GitBranch size={17} className="text-purple-400" />
                            {issue.repo}
                        </p>
                    </div>

                    <div className="rounded-xl border border-purple-500/15 bg-[#0d0c25] p-4">
                        <p className="text-xs text-gray-500">Assigned to</p>
                        <p className="mt-2 flex items-center gap-2 font-semibold">
                            <span className="flex h-7 w-7 items-center justify-center rounded-full bg-gradient-to-br from-purple-500 to-blue-600 text-xs">
                                {issue.assignee}
                            </span>
                            {issue.assignee}
                        </p>
                    </div>

                    <div className="rounded-xl border border-purple-500/15 bg-[#0d0c25] p-4">
                        <p className="text-xs text-gray-500">Reported</p>
                        <p className="mt-2 flex items-center gap-2 text-sm font-semibold">
                            <Clock size={16} className="text-blue-400" />
                            {issue.time}
                        </p>
                    </div>

                    <div className="rounded-xl border border-purple-500/15 bg-[#0d0c25] p-4">
                        <p className="text-xs text-gray-500">Issue category</p>
                        <p className="mt-2 font-semibold">{issue.type}</p>
                    </div>
                </div>

                <div className="mt-6 rounded-xl border border-purple-500/15 bg-[#0d0c25]/70 p-4">
                    <p className="text-xs font-semibold text-purple-300">
                        Issue analysis
                    </p>
                    <p className="mt-2 text-xs leading-relaxed text-gray-400">
                        This issue currently uses sample data. Detailed AI
                        analysis, suggested fixes and verification results
                        will be available after backend integration.
                    </p>
                </div>

                <button
                    onClick={onClose}
                    className="mt-6 w-full rounded-xl bg-gradient-to-r from-purple-600 to-blue-600 px-5 py-3 text-sm font-semibold text-white transition hover:opacity-90"
                >
                    Close Details
                </button>
            </div>
        </div>
    );
}

function Issues() {
    const [search, setSearch] = useState("");
    const [activeFilter, setActiveFilter] = useState("All");
    const [selectedIssue, setSelectedIssue] = useState(null);

    const filters = ["All", "Open", "In Progress", "Resolved", "Critical"];

    const filteredIssues = ISSUES.filter((issue) => {
        const matchesSearch =
            issue.title.toLowerCase().includes(search.toLowerCase()) ||
            issue.repo.toLowerCase().includes(search.toLowerCase()) ||
            issue.id.toLowerCase().includes(search.toLowerCase());

        const matchesFilter =
            activeFilter === "All" ||
            (activeFilter === "Critical"
                ? issue.severity === "Critical"
                : issue.status === activeFilter);

        return matchesSearch && matchesFilter;
    });

    const stats = [
        {
            label: "Total Issues",
            value: ISSUES.length,
            icon: Bug,
            color: "text-purple-400",
            bg: "bg-purple-500/10",
            detail: "Across all repositories",
            filter: "All",
        },
        {
            label: "Critical Issues",
            value: ISSUES.filter((i) => i.severity === "Critical").length,
            icon: ShieldAlert,
            color: "text-red-400",
            bg: "bg-red-500/10",
            detail: "Require immediate attention",
            filter: "Critical",
        },
        {
            label: "In Progress",
            value: ISSUES.filter((i) => i.status === "In Progress").length,
            icon: Clock,
            color: "text-blue-400",
            bg: "bg-blue-500/10",
            detail: "Currently being worked on",
            filter: "In Progress",
        },
        {
            label: "Resolved",
            value: ISSUES.filter((i) => i.status === "Resolved").length,
            icon: CheckCircle2,
            color: "text-emerald-400",
            bg: "bg-emerald-500/10",
            detail: "Successfully fixed",
            filter: "Resolved",
        },
    ];

    return (
        <AppLayout>
            <div className="w-full text-white">
                <div className="max-w-[1500px] mx-auto">

                    {/* Header */}
                    <div className="flex flex-col md:flex-row md:items-center md:justify-between gap-5 mb-9">
                        <div>
                            <div className="flex items-center gap-2 text-purple-400 text-sm mb-2">
                                <Sparkles size={15} />
                                <span>Code Intelligence Center</span>
                            </div>

                            <h1 className="text-3xl md:text-4xl font-bold tracking-tight">
                                Issues
                            </h1>

                            <p className="text-gray-400 mt-2">
                                Track, analyze and manage issues across your repositories.
                            </p>
                        </div>

                        <div className="flex items-center gap-3">
                            <button className="flex items-center gap-2 px-4 py-3 rounded-xl border border-purple-500/30 bg-purple-500/10 text-purple-300 hover:bg-purple-500/20 transition">
                                <Sparkles size={17} />
                                AI Insights
                            </button>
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

                    {/* Issues panel */}
                    <div className="bg-[#111126] border border-purple-500/15 rounded-2xl overflow-hidden">

                        <div className="p-5 md:p-6 border-b border-purple-500/10">
                            <div className="flex flex-col lg:flex-row lg:items-center lg:justify-between gap-5">
                                <div>
                                    <h2 className="text-xl font-semibold">
                                        All Issues
                                    </h2>
                                    <p className="text-gray-500 text-sm mt-1">
                                        Review and track detected issues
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

                        {/* Issue list */}
                        <div className="divide-y divide-purple-500/10">
                            {filteredIssues.length > 0 ? (
                                filteredIssues.map((issue) => (
                                    <button
                                        type="button"
                                        key={issue.id}
                                        onClick={() => setSelectedIssue(issue)}
                                        className="block w-full p-5 text-left transition hover:bg-purple-500/[0.08] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-purple-400 md:p-6"
                                    >
                                        <div className="flex flex-col lg:flex-row lg:items-center lg:justify-between gap-4">
                                            <div className="flex gap-4">
                                                <div className="mt-1 shrink-0">
                                                    {issue.severity === "Critical" ? (
                                                        <AlertTriangle className="text-red-400" size={21} />
                                                    ) : (
                                                        <AlertCircle className="text-purple-400" size={21} />
                                                    )}
                                                </div>

                                                <div>
                                                    <div className="flex flex-wrap items-center gap-2 mb-2">
                                                        <span className="text-xs text-purple-400 font-medium">
                                                            {issue.id}
                                                        </span>

                                                        <span className="text-gray-600">•</span>

                                                        <span className="text-xs text-gray-400 flex items-center gap-1">
                                                            <GitBranch size={13} />
                                                            {issue.repo}
                                                        </span>
                                                    </div>

                                                    <h3 className="font-semibold text-white mb-2">
                                                        {issue.title}
                                                    </h3>

                                                    <p className="text-sm text-gray-400 leading-relaxed max-w-3xl">
                                                        {issue.description}
                                                    </p>

                                                    <div className="flex flex-wrap items-center gap-2 mt-4">
                                                        <span className={`text-xs px-2.5 py-1 rounded-md border ${severityStyles[issue.severity]}`}>
                                                            {issue.severity}
                                                        </span>

                                                        <span className={`text-xs px-2.5 py-1 rounded-md ${statusStyles[issue.status]}`}>
                                                            {issue.status}
                                                        </span>

                                                        <span className="text-xs px-2.5 py-1 rounded-md bg-[#202039] text-gray-400">
                                                            {issue.type}
                                                        </span>
                                                    </div>
                                                </div>
                                            </div>

                                            <div className="flex items-center justify-between lg:justify-end gap-5 lg:min-w-[190px] lg:pl-4">
                                                <div className="text-right">
                                                    <p className="text-xs text-gray-500 mb-2">
                                                        {issue.time}
                                                    </p>

                                                    <div className="flex items-center justify-end gap-2">
                                                        <div className="w-7 h-7 rounded-full bg-gradient-to-br from-purple-500 to-blue-600 flex items-center justify-center text-xs font-semibold">
                                                            {issue.assignee}
                                                        </div>
                                                        <span className="text-xs text-gray-400">
                                                            Assigned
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
                                ))
                            ) : (
                                <div className="py-16 text-center">
                                    <Bug
                                        size={35}
                                        className="mx-auto text-purple-400 mb-4"
                                    />
                                    <h3 className="text-lg font-semibold">
                                        No issues found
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
                            Showing {filteredIssues.length} of {ISSUES.length} issues
                        </div>
                    </div>

                    {/* Bottom note */}
                    <div className="mt-6 flex items-center gap-2 text-xs text-gray-500">
                        <Sparkles size={14} className="text-purple-400" />
                        <span>
                            Issue data is currently sample data. Live repository analysis will be connected later.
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
