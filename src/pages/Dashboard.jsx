
import { useEffect, useState } from "react";
import api from "../services/api";
import { useNavigate, useLocation } from "react-router-dom";
import { getCurrentUser } from "../services/authService";
import {
    Home, Folder, AlertCircle, Sparkles, GitPullRequest, BarChart3, Settings,
    Search, Bell, ChevronDown, ChevronRight, Play, ArrowRight, ArrowUp,
    TriangleAlert, GitBranch, Zap, Check, CheckCircle, Menu, X, Shield,
} from "lucide-react";
import { FaGithub, FaFolder, FaExclamationTriangle, FaCodeBranch } from "react-icons/fa";
import { FaShield } from "react-icons/fa6";

/* ---------- data ---------- */

const NAV = [
    { label: "Dashboard", icon: Home },
    { label: "Repositories", icon: Folder },
    { label: "Issues", icon: AlertCircle, badge: 3 },
    { label: "AI Code Review", icon: Sparkles },
    { label: "Pull Requests", icon: GitPullRequest, badge: 2 },
    { label: "Reports", icon: BarChart3 },
    { label: "Settings", icon: Settings },
];

const STATS = [
    {
        value: "12",
        label: "Total Repositories",
        change: "+2",
        icon: FaFolder,
        color: "#8b5cf6",
        route: "/repositories",
        wave: "M0 60 C20 52 30 40 50 42 S75 46 92 36 S115 8 128 12 S142 28 150 22",
    },
    {
        value: "8",
        label: "Detected Bugs",
        change: "+1",
        icon: FaExclamationTriangle,
        color: "#ec4899",
        route: "/issues",
        wave: "M0 60 C14 46 24 34 40 40 S62 52 78 38 S100 6 118 8 S138 22 150 14",
    },
    {
        value: "5",
        label: "Open Pull Requests",
        change: "+1",
        icon: FaCodeBranch,
        color: "#1d9bf0",
        route: "/pull-requests",
        wave: "M0 60 C18 48 32 36 48 40 S72 44 88 38 S108 30 118 18 S138 4 150 12",
    },
    {
        value: "92%",
        label: "Code Quality",
        change: "+2%",
        icon: FaShield,
        color: "#10d9a0",
        route: "/code-review",
        wave: "M0 58 C14 40 26 36 40 44 S58 42 68 30 S88 36 100 26 S118 8 130 14 S144 10 150 4",
    },
];

const TONES = {
    purple: "border-violet-500/40 bg-violet-600/20 text-violet-300",
    green: "border-emerald-500/30 bg-emerald-500/10 text-emerald-300",
    blue: "border-sky-500/30 bg-sky-500/10 text-sky-300",
    pink: "border-pink-500/30 bg-pink-500/10 text-pink-400",
};

const REPOS = [
    { name: "EdgeGen", desc: "AI for early cancer detection", status: "Analyzing...", tone: "purple", time: "2m ago" },
    { name: "Sarvya", desc: "All-in-one productivity app", status: "Healthy", tone: "green", time: "1h ago" },
    { name: "GenOps", desc: "DevOps automation tools", status: "Good", tone: "blue", time: "3h ago" },
    { name: "AI-Email-Classifier", desc: "Smart email management", status: "Healthy", tone: "green", time: "1d ago" },
];

const ACTIVITY = [
    { title: "AI Code Review Completed", repo: "EdgeGen", time: "2m ago", tag: "Success", tone: "green", icon: Sparkles, bg: "bg-violet-600", dot: "#8b5cf6" },
    { title: "3 New Issues Detected", repo: "Sarvya", time: "15m ago", tag: "High", tone: "pink", icon: TriangleAlert, bg: "bg-pink-600", dot: "#ec4899" },
    { title: "New Pull Request", repo: "GenOps", time: "1h ago", tag: "Open", tone: "blue", icon: GitBranch, bg: "bg-blue-600", dot: "#1d9bf0" },
    { title: "Repository Scan Completed", repo: "AI-Email-Classifier", time: "1d ago", tag: "Success", tone: "green", icon: Check, bg: "bg-emerald-600", dot: "#10d9a0" },
];

const ALL_ACTIVITY = [
    ...ACTIVITY,
    { title: "Repository Added", repo: "EdgeGen", time: "2d ago", tag: "New", tone: "purple", icon: FaFolder, bg: "bg-violet-600", dot: "#8b5cf6" },
    { title: "Code Quality Improved", repo: "Sarvya", time: "2d ago", tag: "Success", tone: "green", icon: Check, bg: "bg-emerald-600", dot: "#10d9a0" },
    { title: "Pull Request Updated", repo: "GenOps", time: "3d ago", tag: "Open", tone: "blue", icon: GitBranch, bg: "bg-blue-600", dot: "#1d9bf0" },
    { title: "Security Scan Completed", repo: "AI-Email-Classifier", time: "3d ago", tag: "Success", tone: "green", icon: Shield, bg: "bg-emerald-600", dot: "#10d9a0" },
];

const TOUR_ITEMS = [
    {
        title: "Dashboard",
        description: "Get a complete overview of your repositories, detected bugs, open pull requests, code quality and recent activity.",
        route: "/dashboard",
    },
    {
        title: "Repositories",
        description: "Connect and manage your GitHub repositories. Monitor repository health, scan status and repository information.",
        route: "/repositories",
    },
    {
        title: "Issues & Bugs",
        description: "Discover detected bugs, review their severity and track issues that need attention.",
        route: "/issues",
    },
    {
        title: "AI Code Review",
        description: "Use AI-powered analysis to identify code problems, code smells and possible improvements.",
        route: "/code-review",
    },
    {
        title: "Pull Requests",
        description: "Track open pull requests and review changes across your repositories.",
        route: "/pull-requests",
    },
    {
        title: "Reports",
        description: "Explore code quality insights, repository analytics and project reports.",
        route: "/reports",
    },
    {
        title: "Settings",
        description: "Manage your profile, preferences, appearance, security and integrations.",
        route: "/settings",
    },
];

const gradientBtn =
    "bg-gradient-to-r from-[#6a00ff] to-[#0a7cff] shadow-[0_0_22px_rgba(79,70,229,0.75)] transition hover:brightness-110";

const panel =
    "rounded-2xl border border-indigo-400/20 bg-gradient-to-br from-[#100d32]/95 to-[#08071f]/95 shadow-[inset_0_0_24px_rgba(79,70,229,0.10)]";

/* ---------- small components ---------- */

function Pill({ tone, children }) {
    return (
        <span className={`inline-block min-w-[84px] rounded-full border px-3 py-1 text-center text-xs font-semibold ${TONES[tone]}`}>
            {children}
        </span>
    );
}

function RocketArt() {
    return (
        <svg viewBox="0 0 64 80" className="absolute right-1 -top-4 h-20 w-16 rotate-[35deg] drop-shadow-[0_0_10px_#8b5cf6]" aria-hidden="true">
            <path d="M24 56 Q32 82 40 56 Z" fill="#f472b6" />
            <path d="M20 36 L6 58 L22 52 Z M44 36 L58 58 L42 52 Z" fill="#7c3aed" />
            <path d="M32 2 C48 16 48 38 42 56 L22 56 C16 38 16 16 32 2 Z" fill="#c4b5fd" />
            <path d="M32 2 C38 8 42 13 44 19 L20 19 C22 13 26 8 32 2 Z" fill="#6366f1" />
            <circle cx="32" cy="31" r="7" fill="#1e3a8a" stroke="#818cf8" strokeWidth="3" />
        </svg>
    );
}

function SidebarOrbits() {
    return (
        <svg viewBox="0 0 256 160" className="pointer-events-none mt-auto w-[calc(100%+3rem)] -mx-6 h-32 shrink-0" fill="none" aria-hidden="true">
            <path d="M0 125 C50 60 130 20 232 30" stroke="#7c3aed" strokeOpacity="0.7" />
            <path d="M0 155 C60 95 130 70 220 85" stroke="#6d28d9" strokeOpacity="0.6" />
            {[[232, 30], [220, 85], [170, 75], [150, 33]].map(([x, y]) => (
                <circle key={`${x}-${y}`} cx={x} cy={y} r="3" fill="#c084fc" style={{ filter: "drop-shadow(0 0 5px #c084fc)" }} />
            ))}
        </svg>
    );
}

/* ---------- sidebar ---------- */

function Sidebar({ isOpen, onClose }) {
    const navigate = useNavigate();
    const location = useLocation();

    const routes = {
        Dashboard: "/dashboard",
        Repositories: "/repositories",
        Issues: "/issues",
        "AI Code Review": "/code-review",
        "Pull Requests": "/pull-requests",
        Reports: "/reports",
        Settings: "/settings",
    };

    return (
        <aside
            className={`fixed inset-y-0 left-0 z-[70] flex h-screen w-64 shrink-0 flex-col overflow-y-auto border-r border-indigo-400/15 bg-gradient-to-b from-[#080820] via-[#080820] to-[#11083b] p-6 transition-transform duration-300 lg:sticky lg:top-0 lg:z-auto lg:translate-x-0 ${isOpen ? "translate-x-0" : "-translate-x-full"}`}
        >
            <div className="mb-10 flex items-center justify-between gap-3">
                <div className="flex items-center gap-3">
                    <span className="grid h-12 w-12 place-items-center rounded-full bg-gradient-to-br from-violet-500 to-blue-600">
                        <FaGithub className="h-8 w-8" />
                    </span>
                    <span className="text-2xl font-bold">
                        Code<span className="text-blue-500">Vanta</span>
                    </span>
                </div>

                <button onClick={onClose} className="rounded-lg p-2 text-indigo-300 hover:bg-white/10 lg:hidden" aria-label="Close sidebar">
                    <X className="h-5 w-5" />
                </button>
            </div>

            <nav className="space-y-2">
                {NAV.map(({ label, icon: Icon, badge }) => {
                    const active = location.pathname === routes[label];

                    return (
                        <button
                            key={label}
                            onClick={() => {
                                navigate(routes[label]);
                                onClose();
                            }}
                            className={`flex w-full items-center gap-4 rounded-xl px-4 py-3 text-left text-sm font-medium transition ${active
                                ? "bg-gradient-to-r from-[#6d14f5] to-[#3716a8] text-white shadow-[0_0_20px_rgba(124,58,237,0.7)]"
                                : "text-indigo-200 hover:bg-white/5"
                                }`}
                        >
                            <Icon className="h-5 w-5 text-violet-400" />
                            <span className="flex-1">{label}</span>
                            {badge && <span className="grid h-6 w-6 place-items-center rounded-full bg-violet-700 text-xs">{badge}</span>}
                        </button>
                    );
                })}
            </nav>

            <SidebarOrbits />

            <div className="relative rounded-2xl border border-violet-500/40 bg-[#120a45]/80 p-5 shadow-[0_0_25px_rgba(109,40,217,0.35)]">
                <RocketArt />
                <h3 className="mt-6 font-bold">Upgrade to Pro</h3>
                <p className="mt-1 text-xs leading-5 text-indigo-300">
                    Unlock advanced<br />AI insights & features.
                </p>
                <button className={`mx-auto mt-4 flex items-center gap-2 rounded-xl px-6 py-2.5 text-sm font-semibold ${gradientBtn}`}>
                    Go Pro <ArrowRight className="h-4 w-4" />
                </button>
            </div>
        </aside>
    );
}

/* ---------- header ---------- */

function Header({ searchQuery, setSearchQuery, onMenuClick, currentUser }) {
    const [showNotifications, setShowNotifications] = useState(false);
    const [showProfile, setShowProfile] = useState(false);

    const [notifications, setNotifications] = useState([
        {
            id: 1,
            title: "AI Code Review Completed",
            message: "Your EdgeGen repository analysis is complete.",
            time: "2 minutes ago",
        },
        {
            id: 2,
            title: "New Issues Detected",
            message: "3 new issues were found in Sarvya.",
            time: "15 minutes ago",
        },
        {
            id: 3,
            title: "New Pull Request",
            message: "A new pull request was created in GenOps.",
            time: "1 hour ago",
        },
    ]);

    const navigate = useNavigate();
    const unreadCount = notifications.length;

    return (
        <header className="flex min-w-0 items-center justify-between gap-3">
            <button onClick={onMenuClick} className="shrink-0 rounded-xl border border-violet-500/30 bg-[#100d38] p-3 text-violet-300 transition hover:bg-violet-600/20 lg:hidden" aria-label="Open navigation menu">
                <Menu className="h-5 w-5" />
            </button>

            <label className="flex min-w-0 flex-1 items-center gap-3 rounded-xl border border-indigo-400/20 bg-[#100d38] px-3 py-3 focus-within:border-violet-500 sm:px-5">
                <Search className="h-5 w-5 shrink-0 text-indigo-300" />
                <input
                    type="search"
                    value={searchQuery}
                    onChange={(e) => setSearchQuery(e.target.value)}
                    placeholder="Search repositories..."
                    className="w-full min-w-0 bg-transparent text-sm outline-none placeholder:text-indigo-300/60"
                />
            </label>

            <div className="flex shrink-0 items-center gap-3 sm:gap-6">
                <div className="relative">
                    <button
                        aria-label="Notifications"
                        onClick={() => {
                            setShowNotifications(!showNotifications);
                            setShowProfile(false);
                        }}
                        className="relative rounded-lg p-1 transition hover:bg-white/5"
                    >
                        <Bell className="h-6 w-6 text-indigo-200" />
                        {unreadCount > 0 && (
                            <span className="absolute -right-2 -top-2 grid h-5 w-5 place-items-center rounded-full bg-pink-600 text-[11px] font-bold">
                                {unreadCount}
                            </span>
                        )}
                    </button>

                    {showNotifications && (
                        <div className="absolute right-0 z-50 mt-4 w-72 overflow-hidden rounded-2xl border border-violet-500/30 bg-[#100d32] shadow-[0_0_30px_rgba(109,40,217,0.3)] sm:w-80">
                            <div className="flex items-center justify-between border-b border-indigo-400/20 p-4">
                                <h3 className="font-bold">Notifications</h3>
                                <button onClick={() => setNotifications([])} className="text-xs text-violet-400 hover:text-violet-300">
                                    Mark all as read
                                </button>
                            </div>

                            {notifications.length > 0 ? (
                                <div className="max-h-80 overflow-y-auto">
                                    {notifications.map((item) => (
                                        <div key={item.id} className="border-b border-indigo-400/10 p-4 transition hover:bg-white/5">
                                            <div className="flex items-start gap-3">
                                                <span className="mt-1 h-2 w-2 shrink-0 rounded-full bg-violet-400 shadow-[0_0_8px_#a78bfa]" />
                                                <div>
                                                    <p className="text-sm font-semibold">{item.title}</p>
                                                    <p className="mt-1 text-xs leading-5 text-indigo-300">{item.message}</p>
                                                    <p className="mt-2 text-[11px] text-indigo-400">{item.time}</p>
                                                </div>
                                            </div>
                                        </div>
                                    ))}
                                </div>
                            ) : (
                                <p className="p-6 text-center text-sm text-indigo-300">You're all caught up!</p>
                            )}
                        </div>
                    )}
                </div>

                <div className="relative">
                    <button
                        aria-label="Account menu"
                        onClick={() => {
                            setShowProfile(!showProfile);
                            setShowNotifications(false);
                        }}
                        className="flex items-center gap-2 rounded-xl p-1 transition hover:bg-white/5"
                    >
                        <span className="grid h-10 w-10 place-items-center overflow-hidden rounded-full border border-violet-400/40 bg-gradient-to-br from-violet-700 to-indigo-800 text-lg font-bold shadow-[0_0_15px_rgba(139,92,246,0.3)]">
                            {currentUser?.avatar_url ? (
                                <img
                                    src={currentUser.avatar_url}
                                    alt="GitHub profile"
                                    className="h-full w-full object-cover"
                                />
                            ) : (
                                (currentUser?.username?.[0] || "G").toUpperCase()
                            )}
                        </span>
                        <ChevronDown className="hidden h-4 w-4 text-indigo-200 sm:block" />
                    </button>

                    {showProfile && (
                        <div className="absolute right-0 z-50 mt-4 w-56 overflow-hidden rounded-2xl border border-violet-500/30 bg-[#100d32] p-2 shadow-[0_0_30px_rgba(109,40,217,0.3)]">
                            <div className="border-b border-indigo-400/20 px-3 py-3">
                                <p className="font-semibold">
                                    {currentUser?.display_name || currentUser?.username || "GitHub User"}
                                </p>
                                <p className="mt-1 text-xs text-indigo-300">
                                    @{currentUser?.username}
                                </p>
                            </div>
                            <button onClick={() => { navigate("/settings"); setShowProfile(false); }} className="mt-2 w-full rounded-lg px-3 py-2.5 text-left text-sm text-indigo-200 transition hover:bg-violet-600/20 hover:text-white">
                                <Settings className="mr-3 inline h-4 w-4" /> Settings
                            </button>
                            <button onClick={() => { navigate("/dashboard"); setShowProfile(false); }} className="w-full rounded-lg px-3 py-2.5 text-left text-sm text-indigo-200 transition hover:bg-violet-600/20 hover:text-white">
                                <Home className="mr-3 inline h-4 w-4" /> Dashboard
                            </button>
                        </div>
                    )}
                </div>
            </div>
        </header>
    );
}

/* ---------- hero illustration ---------- */

function HeroArt() {
    const stars = [[40, 40], [95, 205], [150, 25], [215, 238], [300, 18], [470, 45], [520, 215], [575, 70], [250, 70], [430, 250]];

    return (
        <svg viewBox="0 0 640 276" preserveAspectRatio="xMaxYMid slice" className="pointer-events-none absolute right-0 top-0 hidden h-full w-[52%] xl:block" aria-hidden="true">
            <defs>
                <radialGradient id="rpHalo">
                    <stop offset="0" stopColor="#5b21ff" stopOpacity="0.75" />
                    <stop offset="1" stopColor="#5b21ff" stopOpacity="0" />
                </radialGradient>
                <radialGradient id="rpPlanet" cx="0.22" cy="0.22" r="0.8">
                    <stop offset="0" stopColor="#a855f7" />
                    <stop offset="0.35" stopColor="#4c1dcf" />
                    <stop offset="1" stopColor="#0b0638" />
                </radialGradient>
                <linearGradient id="rpScreen" x1="0" y1="0" x2="1" y2="1">
                    <stop offset="0" stopColor="#0a0730" />
                    <stop offset="0.6" stopColor="#1e1070" />
                    <stop offset="1" stopColor="#4c1d95" />
                </linearGradient>
                <linearGradient id="rpDeck" x1="0" y1="0" x2="1" y2="1">
                    <stop offset="0" stopColor="#4338ca" />
                    <stop offset="1" stopColor="#1a1058" />
                </linearGradient>
                <linearGradient id="rpRing" x1="0" y1="0" x2="1" y2="0">
                    <stop offset="0" stopColor="#a855f7" />
                    <stop offset="0.5" stopColor="#3b82f6" />
                    <stop offset="1" stopColor="#22d3ee" />
                </linearGradient>
                <filter id="rpGlow" x="-50%" y="-50%" width="200%" height="200%">
                    <feGaussianBlur stdDeviation="4" result="blur" />
                    <feMerge>
                        <feMergeNode in="blur" />
                        <feMergeNode in="blur" />
                        <feMergeNode in="SourceGraphic" />
                    </feMerge>
                </filter>
            </defs>

            <ellipse cx="350" cy="150" rx="270" ry="160" fill="url(#rpHalo)" />
            <circle cx="660" cy="245" r="190" fill="url(#rpPlanet)" />
            <path d="M470 245 A190 190 0 0 1 660 55" fill="none" stroke="#c084fc" strokeWidth="2.5" filter="url(#rpGlow)" />

            {stars.map(([x, y], i) => (
                <circle key={i} cx={x} cy={y} r={i % 3 === 0 ? 2.2 : 1.2} fill="#c7d2fe" filter="url(#rpGlow)" />
            ))}

            <ellipse cx="320" cy="232" rx="210" ry="30" fill="url(#rpHalo)" />
            <ellipse cx="320" cy="232" rx="180" ry="22" fill="none" stroke="#7c3aed" strokeWidth="1.5" filter="url(#rpGlow)" />

            <g transform="rotate(-10 330 160)" fill="none" stroke="url(#rpRing)" filter="url(#rpGlow)">
                <path d="M80 160 A250 58 0 0 1 580 160" strokeWidth="2" opacity="0.8" />
            </g>

            <path d="M273 55 L458 33 Q469 32 466 43 L426 188 Q424 195 416 195 L233 190 Q224 190 227 181 L263 63 Q265 56 273 55 Z" fill="#2a1a80" stroke="#a5b4fc" strokeWidth="2" filter="url(#rpGlow)" />
            <path d="M276 63 L454 42 L417 185 L238 181 Z" fill="url(#rpScreen)" />

            <foreignObject x="307" y="74" width="76" height="76">
                <div xmlns="http://www.w3.org/1999/xhtml" className="flex h-full w-full items-center justify-center">
                    <svg viewBox="0 0 496 512" width="76" height="76" fill="#eef2ff">
                        <path d="M165.9 397.4c0 2-2.3 3.6-5.2 3.6-3.3.3-5.6-1.3-5.6-3.6 0-2 2.3-3.6 5.2-3.6 3-.3 5.6 1.3 5.6 3.6zm-31.1-4.5c-.7 2 1.3 4.3 4.3 4.9 2.6 1 5.6 0 6.2-2s-1.3-4.3-4.3-5.2c-2.6-.7-5.5.3-6.2 2.3zm44.2-1.7c-2.9.7-4.9 2.6-4.6 4.9.3 2 2.9 3.3 5.9 2.6 2.9-.7 4.9-2.6 4.6-4.6-.3-1.9-3-3.2-5.9-2.9zM244.8 8C106.1 8 0 113.3 0 252c0 110.9 69.8 205.8 169.5 239.2 12.8 2.3 17.3-5.6 17.3-12.1 0-6.2-.3-40.4-.3-61.4 0 0-70.1 15-84.8-29.8 0 0-11.4-29.1-27.8-36.5 0 0-22.9-15.7 1.6-15.4 0 0 24.8 2 38.4 25.8 21.9 38.4 58.6 27.1 73 20.6 2.3-16 8.8-27.1 16-33.7-56-6.2-112.3-14.3-112.3-110.5 0-27.1 7.5-40.7 23.2-58.1-2.6-6.5-11.1-33.5 2.6-68.4 20.6-6.5 67.9 26.6 67.9 26.6 19.6-5.6 40.7-8.5 61.4-8.5s41.7 2.9 61.4 8.5c0 0 47.3-33.1 67.9-26.6 13.7 34.9 5.2 61.9 2.6 68.4 15.7 17.7 25.5 31.4 25.5 58.1 0 96.5-58.9 104.2-114.9 110.5 9.2 7.8 17 22.9 17 46.4 0 33.7-.3 75.4-.3 83.6 0 6.5 4.6 14.4 17.3 12.1C426.2 457.8 496 362.9 496 252 496 113.3 383.5 8 244.8 8z" />
                    </svg>
                </div>
            </foreignObject>

            <path d="M233 191 L420 195 L466 229 L190 222 Z" fill="url(#rpDeck)" stroke="#818cf8" strokeWidth="1.5" />
            <path d="M190 222 L466 229 L463 237 Q461 240 455 240 L198 233 Q191 232 190 227 Z" fill="#6d4cf0" filter="url(#rpGlow)" />

            <g stroke="#a5b4fc" strokeWidth="3" strokeDasharray="9 4" opacity="0.55">
                <path d="M244 198 L418 202" />
                <path d="M238 204 L424 208" />
                <path d="M231 210 L431 214" />
            </g>

            <path d="M300 216 L358 217.5 L364 224 L297 222.5 Z" fill="#4f46e5" opacity="0.8" />

            <g transform="rotate(-10 330 160)" fill="none" stroke="url(#rpRing)" filter="url(#rpGlow)">
                <path d="M580 160 A250 58 0 0 1 80 160" strokeWidth="2.5" />
                <circle cx="80" cy="160" r="3.5" fill="#e9d5ff" />
                <circle cx="580" cy="160" r="3.5" fill="#a5f3fc" />
            </g>

            <g fill="none" stroke="#a78bfa" strokeLinecap="round" strokeLinejoin="round" filter="url(#rpGlow)">
                <path d="M178 76 l-14 13 14 13 M214 76 l14 13 -14 13 M202 70 l-12 38" strokeWidth="4" />
                <path d="M503 190 l-7 6 7 6 M519 190 l7 6 -7 6 M514 187 l-6 18" strokeWidth="2" />
            </g>
        </svg>
    );
}

/* ---------- hero ---------- */

function Hero({ currentUser }) {
    const [showTour, setShowTour] = useState(false);
    const [step, setStep] = useState(0);
    const navigate = useNavigate();

    const current = TOUR_ITEMS[step];
    const displayName =
        currentUser?.display_name ||
        currentUser?.username ||
        "GitHub User";

    return (
        <>
            <section className="relative overflow-hidden rounded-2xl border border-violet-500/35 bg-gradient-to-r from-[#080722] via-[#0b0735] to-[#130858] p-6 shadow-[0_0_24px_rgba(91,33,255,0.20)] sm:p-8 lg:p-10">
                <div className="relative z-10">
                    <h1 className="text-3xl font-bold lg:text-4xl">
                        Welcome back,{" "}
                        <span className="bg-gradient-to-r from-violet-500 to-blue-400 bg-clip-text text-transparent">{displayName}</span>! 👋
                    </h1>

                    <p className="mt-4 max-w-lg leading-7 text-indigo-200">
                        Your AI-powered development companion is ready. Review, analyze and improve your repositories with ease.
                    </p>

                    <div className="mt-7 flex flex-wrap gap-3 sm:gap-5">
                        <button
                            onClick={() => {
                                window.location.href = `${api.defaults.baseURL}/installations/github/install`;
                            }}
                            className={`flex items-center gap-2 rounded-xl px-5 py-3 text-sm font-semibold sm:px-6 ${gradientBtn}`}
                        >
                            <FaGithub className="h-5 w-5" /> Connect GitHub
                        </button>

                        <button
                            onClick={() => {
                                setStep(0);
                                setShowTour(true);
                            }}
                            className="flex items-center gap-2 rounded-xl border border-violet-500/50 px-5 py-3 text-sm font-medium hover:bg-white/5 sm:px-6"
                        >
                            <Play className="h-4 w-4 text-violet-400" /> View Quick Tour
                        </button>
                    </div>
                </div>

                <HeroArt />
            </section>

            {showTour && (
                <div className="fixed inset-0 z-[100] flex items-center justify-center bg-black/75 p-4 backdrop-blur-sm">
                    <div className="relative w-full max-w-lg rounded-2xl border border-violet-500/40 bg-gradient-to-br from-[#15103c] to-[#08071f] p-6 shadow-[0_0_40px_rgba(124,58,237,0.3)] sm:p-8">
                        <button
                            onClick={() => setShowTour(false)}
                            className="absolute right-5 top-5 rounded-lg p-2 text-indigo-300 hover:bg-white/10"
                            aria-label="Close quick tour"
                        >
                            <X className="h-5 w-5" />
                        </button>

                        <div className="mb-6 flex items-center gap-3">
                            <span className="grid h-12 w-12 place-items-center rounded-xl bg-violet-600/20 text-violet-300">
                                <Sparkles className="h-6 w-6" />
                            </span>
                            <div>
                                <p className="text-xs font-semibold uppercase tracking-widest text-violet-400">CodeVanta Quick Tour</p>
                                <h2 className="text-xl font-bold">Explore your workspace</h2>
                            </div>
                        </div>

                        <div className="mb-6 flex gap-1.5">
                            {TOUR_ITEMS.map((item, index) => (
                                <div
                                    key={item.title}
                                    className={`h-1.5 flex-1 rounded-full ${index <= step ? "bg-violet-500" : "bg-indigo-950"}`}
                                />
                            ))}
                        </div>

                        <p className="text-xs text-indigo-400">STEP {step + 1} OF {TOUR_ITEMS.length}</p>
                        <h3 className="mt-3 text-2xl font-bold text-white">{current.title}</h3>
                        <p className="mt-3 min-h-20 text-sm leading-7 text-indigo-200">{current.description}</p>

                        <div className="mt-7 flex flex-wrap items-center justify-between gap-3">
                            <button onClick={() => setShowTour(false)} className="text-sm text-indigo-300 hover:text-white">
                                Skip tour
                            </button>

                            <div className="flex gap-2">
                                <button
                                    disabled={step === 0}
                                    onClick={() => setStep((prev) => prev - 1)}
                                    className="rounded-xl border border-violet-500/30 px-4 py-2.5 text-sm disabled:opacity-30"
                                >
                                    Previous
                                </button>

                                {step < TOUR_ITEMS.length - 1 ? (
                                    <button onClick={() => setStep((prev) => prev + 1)} className={`rounded-xl px-5 py-2.5 text-sm font-semibold ${gradientBtn}`}>
                                        Next <ArrowRight className="ml-1 inline h-4 w-4" />
                                    </button>
                                ) : (
                                    <button
                                        onClick={() => {
                                            setShowTour(false);
                                            navigate(current.route);
                                        }}
                                        className={`rounded-xl px-5 py-2.5 text-sm font-semibold ${gradientBtn}`}
                                    >
                                        Explore <ArrowRight className="ml-1 inline h-4 w-4" />
                                    </button>
                                )}
                            </div>
                        </div>
                    </div>
                </div>
            )}
        </>
    );
}

/* ---------- stat cards ---------- */

function StatCard({ value, label, change, icon: Icon, color, wave, route }) {
    const id = `wave-${color.slice(1)}`;
    const navigate = useNavigate();

    return (
        <button
            type="button"
            onClick={() => navigate(route)}
            aria-label={`Open ${label}`}
            className="group relative w-full cursor-pointer overflow-hidden rounded-2xl border p-5 text-left transition duration-300 hover:-translate-y-1 hover:brightness-125 sm:p-6"
            style={{
                borderColor: `${color}99`,
                background: `radial-gradient(circle at 12% 50%, ${color}30, transparent 55%), linear-gradient(135deg, ${color}20, #0b092b 70%, ${color}14)`,
                boxShadow: `0 0 14px ${color}18, inset 0 0 18px ${color}12`,
            }}
        >
            <div className="flex items-center gap-4 py-1 sm:gap-5">
                <span className="relative shrink-0" style={{ filter: `drop-shadow(0 0 12px ${color})` }}>
                    <Icon className="h-10 w-10 sm:h-12 sm:w-12" style={{ color }} />
                    {Icon === FaShield && <Check className="absolute inset-0 m-auto h-7 w-7 text-white" strokeWidth={4} />}
                </span>

                <div className="relative z-10">
                    <p className="text-3xl font-bold">{value}</p>
                    <p className="text-sm text-indigo-100">{label}</p>
                </div>
            </div>

            <span className="absolute right-5 top-4 flex items-center text-sm font-semibold text-emerald-400">
                <ArrowUp className="h-3.5 w-3.5" /> {change}
            </span>

            <svg viewBox="0 0 150 60" className="absolute bottom-0 right-0 h-16 w-40" preserveAspectRatio="none" fill="none" aria-hidden="true">
                <defs>
                    <linearGradient id={id} x1="0" y1="0" x2="0" y2="1">
                        <stop offset="0" stopColor={color} stopOpacity="0.5" />
                        <stop offset="1" stopColor={color} stopOpacity="0" />
                    </linearGradient>
                </defs>
                <path d={`${wave} L150 60 L0 60 Z`} fill={`url(#${id})`} />
                <path d={wave} stroke={color} strokeWidth="2.5" style={{ filter: `drop-shadow(0 0 4px ${color})` }} />
            </svg>

            <span className="absolute bottom-2 right-4 text-[10px] text-indigo-300 opacity-0 transition group-hover:opacity-100">
                View details <ArrowRight className="ml-1 inline h-3 w-3" />
            </span>
        </button>
    );
}

/* ---------- panel header ---------- */

function PanelHeader({ icon: Icon, iconClass, title, onViewAll }) {
    return (
        <div className="mb-3 flex items-center justify-between gap-2">
            <h2 className="flex items-center gap-3 text-lg font-bold sm:gap-4 sm:text-xl">
                <Icon className={`h-6 w-6 shrink-0 ${iconClass}`} /> {title}
            </h2>

            <button
                onClick={onViewAll}
                className="flex shrink-0 items-center gap-2 text-sm font-medium text-blue-400 hover:text-blue-300"
            >
                View All <ArrowRight className="h-4 w-4" />
            </button>
        </div>
    );
}

/* ---------- repositories ---------- */

function Repositories({ searchQuery }) {
    const navigate = useNavigate();

    const filteredRepos = REPOS.filter((repo) =>
        `${repo.name} ${repo.desc}`.toLowerCase().includes(searchQuery.toLowerCase())
    );

    return (
        <section className={`${panel} min-w-0 p-4 sm:p-6`}>
            <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
                <h2 className="flex items-center gap-3 text-lg font-bold sm:text-xl">
                    <Folder className="h-6 w-6 text-violet-500" />
                    Your Repositories
                </h2>

                <span className="text-xs text-indigo-300">
                    {filteredRepos.length} {filteredRepos.length === 1 ? "repository" : "repositories"} found
                </span>
            </div>

            {filteredRepos.length > 0 ? (
                <ul className="divide-y divide-indigo-400/10">
                    {filteredRepos.map((repo) => (
                        <li
                            key={repo.name}
                            onClick={() => navigate("/repositories")}
                            onKeyDown={(e) => e.key === "Enter" && navigate("/repositories")}
                            role="button"
                            tabIndex={0}
                            className="flex min-w-0 cursor-pointer items-center gap-3 rounded-lg px-1 py-2.5 transition hover:bg-violet-500/10 sm:gap-4 sm:px-2"
                        >
                            <FaGithub className="h-8 w-8 shrink-0 sm:h-9 sm:w-9" />

                            <div className="min-w-0 flex-1">
                                <p className="truncate text-sm font-semibold">{repo.name}</p>
                                <p className="truncate text-xs text-indigo-300">{repo.desc}</p>
                            </div>

                            <Pill tone={repo.tone}>{repo.status}</Pill>
                            <span className="hidden w-16 text-xs text-indigo-300 sm:block">{repo.time}</span>
                            <ChevronRight className="h-5 w-5 shrink-0 text-indigo-200" />
                        </li>
                    ))}
                </ul>
            ) : (
                <p className="py-8 text-center text-sm text-indigo-300">
                    No repositories found matching "{searchQuery}".
                </p>
            )}
        </section>
    );
}

/* ---------- recent activity ---------- */

function RecentActivity() {
    const [showAll, setShowAll] = useState(false);

    return (
        <>
            <section className={`${panel} min-w-0 p-4 sm:p-6`}>
                <PanelHeader
                    icon={Zap}
                    iconClass="fill-pink-500 text-pink-500"
                    title="Recent Activity"
                    onViewAll={() => setShowAll(true)}
                />

                <ul>
                    {ACTIVITY.map(({ title, repo, time, tag, tone, icon: Icon, bg, dot }, i) => (
                        <li key={title} className="relative flex min-w-0 items-center gap-3 pl-7 sm:gap-4 sm:pl-8">
                            {i < ACTIVITY.length - 1 && (
                                <span className="absolute left-[5px] top-1/2 h-full w-px bg-violet-500/50" />
                            )}

                            <span
                                className="absolute left-0 top-1/2 h-3 w-3 -translate-y-1/2 rounded-full"
                                style={{ background: dot, boxShadow: `0 0 10px ${dot}` }}
                            />

                            <span className={`grid h-9 w-9 shrink-0 place-items-center rounded-full sm:h-10 sm:w-10 ${bg}`}>
                                <Icon className="h-5 w-5" />
                            </span>

                            <div className="flex min-w-0 flex-1 items-center gap-2 border-b border-indigo-400/10 py-2.5 sm:gap-3">
                                <div className="min-w-0 flex-1">
                                    <p className="truncate text-sm font-semibold">{title}</p>
                                    <p className="truncate text-xs text-indigo-300">{repo} • {time}</p>
                                </div>
                                <Pill tone={tone}>{tag}</Pill>
                            </div>
                        </li>
                    ))}
                </ul>
            </section>

            {showAll && (
                <div
                    className="fixed inset-0 z-[100] flex items-center justify-center bg-black/75 p-4 backdrop-blur-sm"
                    onClick={() => setShowAll(false)}
                >
                    <div
                        className="w-full max-w-2xl overflow-hidden rounded-2xl border border-violet-500/40 bg-gradient-to-br from-[#15103c] to-[#08071f] shadow-[0_0_40px_rgba(124,58,237,0.3)]"
                        onClick={(e) => e.stopPropagation()}
                    >
                        <div className="flex items-center justify-between border-b border-indigo-400/20 p-5 sm:p-6">
                            <div>
                                <h2 className="text-xl font-bold">All Recent Activity</h2>
                                <p className="mt-1 text-xs text-indigo-300">
                                    {ALL_ACTIVITY.length} activities in your workspace
                                </p>
                            </div>

                            <button
                                onClick={() => setShowAll(false)}
                                className="rounded-lg p-2 text-indigo-300 hover:bg-white/10"
                                aria-label="Close activity history"
                            >
                                <X className="h-5 w-5" />
                            </button>
                        </div>

                        <div className="max-h-[65vh] overflow-y-auto p-5 sm:p-6">
                            {ALL_ACTIVITY.map(({ title, repo, time, tag, tone, icon: Icon, bg, dot }) => (
                                <div key={`${title}-${repo}`} className="flex items-center gap-3 border-b border-indigo-400/10 py-4 last:border-0">
                                    <span
                                        className="h-2.5 w-2.5 shrink-0 rounded-full"
                                        style={{ background: dot, boxShadow: `0 0 8px ${dot}` }}
                                    />

                                    <span className={`grid h-10 w-10 shrink-0 place-items-center rounded-full ${bg}`}>
                                        <Icon className="h-5 w-5" />
                                    </span>

                                    <div className="min-w-0 flex-1">
                                        <p className="text-sm font-semibold">{title}</p>
                                        <p className="mt-1 text-xs text-indigo-300">{repo} • {time}</p>
                                    </div>

                                    <Pill tone={tone}>{tag}</Pill>
                                </div>
                            ))}
                        </div>
                    </div>
                </div>
            )}
        </>
    );
}

/* ---------- page ---------- */

export default function Dashboard() {
    const navigate = useNavigate();
    const location = useLocation();

    const [searchQuery, setSearchQuery] = useState("");
    const [isSidebarOpen, setIsSidebarOpen] = useState(false);
    const [authStatus, setAuthStatus] = useState("loading");
    const [currentUser, setCurrentUser] = useState(null);
    const [showGitHubConnected, setShowGitHubConnected] = useState(
        () =>
            new URLSearchParams(location.search).get("github_app") === "connected"
    );

    // Remove the query parameter so the popup does not reappear on refresh.
    useEffect(() => {
        if (
            new URLSearchParams(location.search).get("github_app") === "connected"
        ) {
            navigate("/dashboard", { replace: true });
        }
    }, [location.search, navigate]);

    // Automatically dismiss the GitHub connection notification after five seconds.
    useEffect(() => {
        if (!showGitHubConnected) return;

        const timer = setTimeout(() => {
            setShowGitHubConnected(false);
        }, 5000);

        return () => clearTimeout(timer);
    }, [showGitHubConnected]);

    useEffect(() => {
        let isMounted = true;

        const verifySession = async () => {
            try {
                const user = await getCurrentUser();

                if (isMounted) {
                    setCurrentUser(user);
                    setAuthStatus("authenticated");
                }
            } catch (error) {
                if (!isMounted) return;

                if (error.response?.status === 401) {
                    navigate("/login", { replace: true });
                } else {
                    console.error("Session verification failed:", error);
                    setAuthStatus("error");
                }
            }
        };

        verifySession();

        return () => {
            isMounted = false;
        };
    }, [navigate]);

    if (authStatus === "loading") {
        return (
            <div className="flex min-h-screen items-center justify-center bg-[#05051b] text-white">
                <div className="text-center">
                    <div className="mx-auto h-10 w-10 animate-spin rounded-full border-4 border-violet-500/30 border-t-violet-400" />
                    <p className="mt-4 text-sm text-indigo-300">
                        Verifying your session...
                    </p>
                </div>
            </div>
        );
    }

    if (authStatus === "error") {
        return (
            <div className="flex min-h-screen items-center justify-center bg-[#05051b] px-4 text-white">
                <div className="text-center">
                    <h2 className="text-xl font-bold">Unable to verify your session</h2>
                    <p className="mt-2 text-sm text-indigo-300">
                        Please check that the backend is running and try again.
                    </p>
                    <button
                        onClick={() => window.location.reload()}
                        className="mt-5 rounded-xl bg-violet-600 px-5 py-3 text-sm font-semibold hover:bg-violet-500"
                    >
                        Try Again
                    </button>
                </div>
            </div>
        );
    }

    return (
        <div className="flex min-h-screen min-w-0 overflow-x-hidden bg-[#05051b] bg-[radial-gradient(circle_at_0%_100%,#26066b_0%,transparent_22%),radial-gradient(circle_at_100%_100%,#092b82_0%,transparent_22%),radial-gradient(circle_at_60%_0%,#10084a_0%,transparent_35%)] text-white">

            {/* GitHub connection success notification */}
            {showGitHubConnected && (
                <div className="fixed right-6 top-6 z-[200] flex max-w-[calc(100vw-3rem)] items-center gap-3 rounded-xl border border-emerald-500/30 bg-[#101827] px-5 py-4 shadow-2xl shadow-emerald-500/10">
                    <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-emerald-500/15">
                        <CheckCircle className="h-5 w-5 text-emerald-400" />
                    </div>

                    <div>
                        <p className="text-sm font-semibold text-white">
                            GitHub Connected Successfully!
                        </p>
                        <p className="mt-1 text-xs text-slate-400">
                            Your GitHub account is now connected to CodeVanta.
                        </p>
                    </div>

                    <button
                        onClick={() => setShowGitHubConnected(false)}
                        className="ml-2 rounded-lg p-1 text-slate-400 transition hover:bg-white/10 hover:text-white"
                        aria-label="Dismiss notification"
                    >
                        <X className="h-4 w-4" />
                    </button>
                </div>
            )}

            {isSidebarOpen && (
                <button
                    onClick={() => setIsSidebarOpen(false)}
                    className="fixed inset-0 z-[60] bg-black/60 backdrop-blur-sm lg:hidden"
                    aria-label="Close navigation menu"
                />
            )}

            <Sidebar
                isOpen={isSidebarOpen}
                onClose={() => setIsSidebarOpen(false)}
            />

            <main className="min-w-0 flex-1 space-y-6 p-3 sm:p-6 lg:p-8">
                <Header
                    searchQuery={searchQuery}
                    setSearchQuery={setSearchQuery}
                    onMenuClick={() => setIsSidebarOpen(true)}
                    currentUser={currentUser}
                />

                <Hero currentUser={currentUser} />

                <div className="grid gap-4 sm:grid-cols-2 sm:gap-6 xl:grid-cols-4">
                    {STATS.map((stat) => (
                        <StatCard key={stat.label} {...stat} />
                    ))}
                </div>

                <div className="grid min-w-0 gap-6 xl:grid-cols-[1.1fr_1fr]">
                    <Repositories searchQuery={searchQuery} />
                    <RecentActivity />
                </div>
            </main>
        </div>
    );
}
