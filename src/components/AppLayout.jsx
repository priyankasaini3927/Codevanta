
import { useState } from "react";
import { useNavigate, useLocation } from "react-router-dom";
import {
    Home,
    Folder,
    AlertCircle,
    Sparkles,
    GitPullRequest,
    BarChart3,
    Settings,
    ArrowRight,
    ChevronDown,
    Menu,
    X,
} from "lucide-react";
import { FaGithub } from "react-icons/fa";

const NAV = [
    { label: "Dashboard", icon: Home, path: "/dashboard" },
    { label: "Repositories", icon: Folder, path: "/repositories" },
    { label: "Issues", icon: AlertCircle, path: "/issues", badge: 3 },
    { label: "AI Code Review", icon: Sparkles, path: "/code-review" },
    { label: "Pull Requests", icon: GitPullRequest, path: "/pull-requests", badge: 2 },
    { label: "Reports", icon: BarChart3, path: "/reports" },
    { label: "Settings", icon: Settings, path: "/settings" },
];

function Sidebar({ onClose }) {
    const navigate = useNavigate();
    const location = useLocation();

    return (
        <aside className="flex h-full w-64 shrink-0 flex-col overflow-y-auto border-r border-indigo-400/15 bg-gradient-to-b from-[#080820] via-[#080820] to-[#11083b] p-6">
            <div className="mb-10 flex items-center justify-between gap-3">
                <div className="flex items-center gap-3">
                    <span className="grid h-12 w-12 place-items-center rounded-full bg-gradient-to-br from-violet-500 to-blue-600">
                        <FaGithub className="h-8 w-8" />
                    </span>
                    <span className="text-2xl font-bold">
                        Code<span className="text-blue-500">Vanta</span>
                    </span>
                </div>

                <button
                    onClick={onClose}
                    className="rounded-lg p-2 text-indigo-300 hover:bg-white/10 lg:hidden"
                    aria-label="Close sidebar"
                >
                    <X className="h-5 w-5" />
                </button>
            </div>

            <nav className="space-y-2">
                {NAV.map(({ label, icon: Icon, path, badge }) => {
                    const active = location.pathname === path;

                    return (
                        <button
                            key={label}
                            onClick={() => {
                                navigate(path);
                                onClose();
                            }}
                            className={`flex w-full items-center gap-4 rounded-xl px-4 py-3 text-left text-sm font-medium transition ${active
                                    ? "bg-gradient-to-r from-[#6d14f5] to-[#3716a8] text-white shadow-[0_0_20px_rgba(124,58,237,0.7)]"
                                    : "text-indigo-200 hover:bg-white/5"
                                }`}
                        >
                            <Icon className="h-5 w-5 text-violet-400" />
                            <span className="flex-1">{label}</span>

                            {badge && (
                                <span className="grid h-6 w-6 place-items-center rounded-full bg-violet-700 text-xs">
                                    {badge}
                                </span>
                            )}
                        </button>
                    );
                })}
            </nav>

            <svg
                viewBox="0 0 256 160"
                className="pointer-events-none mt-auto w-[calc(100%+3rem)] -mx-6 h-32 shrink-0"
                fill="none"
                aria-hidden="true"
            >
                <path d="M0 125 C50 60 130 20 232 30" stroke="#7c3aed" strokeOpacity="0.7" />
                <path d="M0 155 C60 95 130 70 220 85" stroke="#6d28d9" strokeOpacity="0.6" />
                {[[232, 30], [220, 85], [170, 75], [150, 33]].map(([x, y]) => (
                    <circle key={`${x}-${y}`} cx={x} cy={y} r="3" fill="#c084fc" />
                ))}
            </svg>

            <div className="relative rounded-2xl border border-violet-500/40 bg-[#120a45]/80 p-5 shadow-[0_0_25px_rgba(109,40,217,0.35)]">
                <h3 className="font-bold">Upgrade to Pro</h3>
                <p className="mt-1 text-xs leading-5 text-indigo-300">
                    Unlock advanced<br />AI insights &amp; features.
                </p>
                <button className="mx-auto mt-4 flex items-center gap-2 rounded-xl bg-gradient-to-r from-[#6a00ff] to-[#0a7cff] px-6 py-2.5 text-sm font-semibold shadow-[0_0_22px_rgba(79,70,229,0.75)] transition hover:brightness-110">
                    Go Pro <ArrowRight className="h-4 w-4" />
                </button>
            </div>
        </aside>
    );
}

export default function AppLayout({ children }) {
    const [isSidebarOpen, setIsSidebarOpen] = useState(false);

    return (
        <div className="flex min-h-screen min-w-0 overflow-x-hidden bg-[#05051b] bg-[radial-gradient(circle_at_0%_100%,#26066b_0%,transparent_22%),radial-gradient(circle_at_100%_100%,#092b82_0%,transparent_22%),radial-gradient(circle_at_60%_0%,#10084a_0%,transparent_35%)] text-white">

            {isSidebarOpen && (
                <button
                    onClick={() => setIsSidebarOpen(false)}
                    className="fixed inset-0 z-[60] bg-black/60 backdrop-blur-sm lg:hidden"
                    aria-label="Close navigation menu"
                />
            )}

            <div
                className={`fixed inset-y-0 left-0 z-[70] h-screen transition-transform duration-300 lg:sticky lg:top-0 lg:z-auto lg:translate-x-0 ${isSidebarOpen ? "translate-x-0" : "-translate-x-full"
                    }`}
            >
                <Sidebar onClose={() => setIsSidebarOpen(false)} />
            </div>

            <main className="min-w-0 flex-1 p-3 sm:p-6 lg:p-8">
                <button
                    onClick={() => setIsSidebarOpen(true)}
                    className="mb-5 rounded-xl border border-violet-500/30 bg-[#100d38] p-3 text-violet-300 transition hover:bg-violet-600/20 lg:hidden"
                    aria-label="Open navigation menu"
                >
                    <Menu className="h-5 w-5" />
                </button>

                {children}
            </main>
        </div>
    );
}
