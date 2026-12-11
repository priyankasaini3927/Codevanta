
import { useState } from "react";
import {
    Search,
    FolderGit2,
    GitBranch,
    Clock,
    ArrowUpRight,
    Activity,
    ShieldCheck,
    AlertTriangle,
    Sparkles,
    X,
    Code2,
} from "lucide-react";
import { FaGithub } from "react-icons/fa";
import AppLayout from "../components/AppLayout";

const REPOSITORIES = [
    {
        name: "EdgeGen",
        description: "AI for early cancer detection",
        language: "Python",
        status: "Analyzing",
        updated: "2 minutes ago",
        branches: 4,
        issues: 3,
        tone: "purple",
    },
    {
        name: "Sarvya",
        description: "All-in-one productivity application",
        language: "JavaScript",
        status: "Healthy",
        updated: "1 hour ago",
        branches: 6,
        issues: 0,
        tone: "green",
    },
    {
        name: "GenOps",
        description: "DevOps automation tools",
        language: "Python",
        status: "Good",
        updated: "3 hours ago",
        branches: 3,
        issues: 1,
        tone: "blue",
    },
    {
        name: "AI-Email-Classifier",
        description: "Smart email classification and auto-reply",
        language: "Python",
        status: "Healthy",
        updated: "1 day ago",
        branches: 2,
        issues: 0,
        tone: "green",
    },
];

const statusStyles = {
    Healthy: "border-emerald-400/30 bg-emerald-500/10 text-emerald-300",
    Good: "border-sky-400/30 bg-sky-500/10 text-sky-300",
    Analyzing: "border-violet-400/30 bg-violet-500/10 text-violet-300",
};

function RepositoryCard({ repo, onClick }) {
    const StatusIcon =
        repo.status === "Healthy"
            ? ShieldCheck
            : repo.status === "Analyzing"
                ? Sparkles
                : Activity;

    return (
        <button
            type="button"
            onClick={onClick}
            className="group w-full cursor-pointer rounded-2xl border border-violet-400/20 bg-gradient-to-br from-[#100d32]/95 to-[#08071f]/95 p-6 text-left shadow-[inset_0_0_24px_rgba(79,70,229,0.08)] transition duration-300 hover:-translate-y-1 hover:border-violet-400/50 hover:shadow-[0_0_24px_rgba(109,40,217,0.18)]"
        >
            <div className="flex items-start justify-between">
                <div className="flex items-center gap-4">
                    <div className="grid h-12 w-12 place-items-center rounded-xl border border-violet-400/20 bg-violet-600/15">
                        <FaGithub className="h-7 w-7 text-violet-300" />
                    </div>

                    <div>
                        <h3 className="text-lg font-bold">{repo.name}</h3>
                        <p className="mt-1 text-xs text-indigo-300">
                            {repo.description}
                        </p>
                    </div>
                </div>

                <ArrowUpRight className="h-5 w-5 text-indigo-400 transition group-hover:text-violet-300" />
            </div>

            <div className="mt-6">
                <span className={`inline-flex items-center gap-2 rounded-full border px-3 py-1.5 text-xs font-semibold ${statusStyles[repo.status]}`}>
                    <StatusIcon className="h-3.5 w-3.5" />
                    {repo.status}
                </span>
            </div>

            <div className="mt-6 grid grid-cols-2 gap-4 border-t border-indigo-400/10 pt-5">
                <div>
                    <p className="text-xs text-indigo-400">Language</p>
                    <p className="mt-2 text-sm font-medium">{repo.language}</p>
                </div>

                <div>
                    <p className="text-xs text-indigo-400">Branches</p>
                    <p className="mt-2 flex items-center gap-2 text-sm font-medium">
                        <GitBranch className="h-4 w-4 text-violet-400" />
                        {repo.branches}
                    </p>
                </div>

                <div>
                    <p className="text-xs text-indigo-400">Detected issues</p>
                    <p className="mt-2 flex items-center gap-2 text-sm font-medium">
                        <AlertTriangle className="h-4 w-4 text-pink-400" />
                        {repo.issues}
                    </p>
                </div>

                <div>
                    <p className="text-xs text-indigo-400">Last updated</p>
                    <p className="mt-2 flex items-center gap-2 text-xs font-medium">
                        <Clock className="h-4 w-4 text-blue-400" />
                        {repo.updated}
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

    const StatusIcon =
        repo.status === "Healthy"
            ? ShieldCheck
            : repo.status === "Analyzing"
                ? Sparkles
                : Activity;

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
                <div className="flex items-start justify-between">
                    <div className="flex items-center gap-4">
                        <div className="grid h-14 w-14 place-items-center rounded-xl border border-violet-400/20 bg-violet-600/15">
                            <FaGithub className="h-8 w-8 text-violet-300" />
                        </div>

                        <div>
                            <h2 id="repository-modal-title" className="text-2xl font-bold">
                                {repo.name}
                            </h2>
                            <p className="mt-1 text-sm text-indigo-300">
                                Repository overview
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

                <p className="mt-6 text-sm leading-relaxed text-gray-300">
                    {repo.description}
                </p>

                <div className="mt-6">
                    <span className={`inline-flex items-center gap-2 rounded-full border px-3 py-2 text-xs font-semibold ${statusStyles[repo.status]}`}>
                        <StatusIcon size={15} />
                        {repo.status}
                    </span>
                </div>

                <div className="mt-7 grid grid-cols-2 gap-4">
                    <div className="rounded-xl border border-violet-400/15 bg-[#0c0a29] p-4">
                        <Code2 className="mb-3 text-violet-400" size={21} />
                        <p className="text-xs text-indigo-300">Primary language</p>
                        <p className="mt-1 font-semibold">{repo.language}</p>
                    </div>

                    <div className="rounded-xl border border-violet-400/15 bg-[#0c0a29] p-4">
                        <GitBranch className="mb-3 text-violet-400" size={21} />
                        <p className="text-xs text-indigo-300">Branches</p>
                        <p className="mt-1 font-semibold">{repo.branches}</p>
                    </div>

                    <div className="rounded-xl border border-violet-400/15 bg-[#0c0a29] p-4">
                        <AlertTriangle className="mb-3 text-pink-400" size={21} />
                        <p className="text-xs text-indigo-300">Detected issues</p>
                        <p className="mt-1 font-semibold">{repo.issues}</p>
                    </div>

                    <div className="rounded-xl border border-violet-400/15 bg-[#0c0a29] p-4">
                        <Clock className="mb-3 text-blue-400" size={21} />
                        <p className="text-xs text-indigo-300">Last updated</p>
                        <p className="mt-1 text-sm font-semibold">{repo.updated}</p>
                    </div>
                </div>

                <div className="mt-7 rounded-xl border border-indigo-400/15 bg-[#0c0a29]/70 p-4">
                    <p className="text-xs font-semibold text-indigo-300">
                        Repository information
                    </p>
                    <p className="mt-2 text-xs leading-relaxed text-gray-400">
                        These details currently use sample data. Actual GitHub
                        repository information will be displayed after backend
                        and GitHub integration.
                    </p>
                </div>

                <button
                    onClick={onClose}
                    className="mt-6 w-full rounded-xl bg-gradient-to-r from-[#6a00ff] to-[#0a7cff] px-5 py-3 text-sm font-semibold text-white shadow-[0_0_20px_rgba(79,70,229,0.25)] transition hover:opacity-90"
                >
                    Close Details
                </button>
            </div>
        </div>
    );
}

export default function Repositories() {
    const [search, setSearch] = useState("");
    const [filter, setFilter] = useState("All");
    const [selectedRepo, setSelectedRepo] = useState(null);

    const filters = ["All", "Healthy", "Good", "Analyzing"];

    const filteredRepositories = REPOSITORIES.filter((repo) => {
        const matchesSearch =
            `${repo.name} ${repo.description} ${repo.language}`
                .toLowerCase()
                .includes(search.toLowerCase());

        const matchesFilter =
            filter === "All" || repo.status === filter;

        return matchesSearch && matchesFilter;
    });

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

                    <button
                        disabled
                        title="GitHub OAuth integration will be added later"
                        className="flex cursor-not-allowed items-center gap-2 rounded-xl bg-gradient-to-r from-[#6a00ff] to-[#0a7cff] px-5 py-3 text-sm font-semibold opacity-70 shadow-[0_0_20px_rgba(79,70,229,0.35)]"
                    >
                        <FaGithub className="h-5 w-5" />
                        Connect GitHub
                    </button>
                </div>

                {/* Summary cards */}
                <div className="mt-8 grid gap-5 sm:grid-cols-2 xl:grid-cols-4">
                    {[
                        {
                            label: "Total Repositories",
                            value: REPOSITORIES.length,
                            icon: FolderGit2,
                            color: "text-violet-400",
                        },
                        {
                            label: "Healthy",
                            value: REPOSITORIES.filter(r => r.status === "Healthy").length,
                            icon: ShieldCheck,
                            color: "text-emerald-400",
                        },
                        {
                            label: "Analyzing",
                            value: REPOSITORIES.filter(r => r.status === "Analyzing").length,
                            icon: Sparkles,
                            color: "text-purple-400",
                        },
                        {
                            label: "Detected Issues",
                            value: REPOSITORIES.reduce((sum, r) => sum + r.issues, 0),
                            icon: AlertTriangle,
                            color: "text-pink-400",
                        },
                    ].map(({ label, value, icon: Icon, color }) => (
                        <div
                            key={label}
                            className="rounded-2xl border border-violet-400/20 bg-gradient-to-br from-[#100d32]/95 to-[#08071f]/95 p-5"
                        >
                            <div className="flex items-center justify-between">
                                <p className="text-sm text-indigo-300">{label}</p>
                                <Icon className={`h-6 w-6 ${color}`} />
                            </div>
                            <p className="mt-4 text-3xl font-bold">{value}</p>
                        </div>
                    ))}
                </div>

                {/* Search and filters */}
                <div className="mt-9 flex flex-col justify-between gap-5 lg:flex-row lg:items-center">
                    <div>
                        <h2 className="text-xl font-bold">Your Repositories</h2>
                        <p className="mt-1 text-xs text-indigo-300">
                            Browse and monitor your projects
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

                {/* Repository cards */}
                <div className="mt-6 grid gap-5 xl:grid-cols-2">
                    {filteredRepositories.length > 0 ? (
                        filteredRepositories.map((repo) => (
                            <RepositoryCard
                                key={repo.name}
                                repo={repo}
                                onClick={() => setSelectedRepo(repo)}
                            />
                        ))
                    ) : (
                        <div className="col-span-full rounded-2xl border border-violet-400/20 bg-[#100d32]/70 p-12 text-center">
                            <Search className="mx-auto h-9 w-9 text-violet-400" />
                            <h3 className="mt-4 font-semibold">
                                No repositories found
                            </h3>
                            <p className="mt-2 text-sm text-indigo-300">
                                Try another search term or filter.
                            </p>
                            <button
                                onClick={() => {
                                    setSearch("");
                                    setFilter("All");
                                }}
                                className="mt-5 text-sm font-semibold text-violet-400 hover:text-violet-300"
                            >
                                Clear filters
                            </button>
                        </div>
                    )}
                </div>

                <p className="mt-6 text-xs text-indigo-400">
                    Showing {filteredRepositories.length} of {REPOSITORIES.length} repositories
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
