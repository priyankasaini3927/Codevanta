
import { useEffect, useRef, useState } from "react";
import {
    Settings as SettingsIcon,
    User,
    Bell,
    Shield,
    Palette,
    Save,
    Camera,
    Lock,
    Mail,
    Sparkles,
    ChevronRight,
    Check,
    X,
    Eye,
    EyeOff,
    Moon,
    Sun,
    Smartphone,
    KeyRound,
    AlertCircle,
} from "lucide-react";
import { FaGithub } from "react-icons/fa";
import AppLayout from "../components/AppLayout";

const readStorage = (key, fallback) => {
    try {
        const value = localStorage.getItem(key);
        return value ? JSON.parse(value) : fallback;
    } catch {
        return fallback;
    }
};

const ACCENTS = [
    { id: "purple", name: "Purple Galaxy", colors: ["#8b5cf6", "#a855f7"] },
    { id: "blue", name: "Electric Blue", colors: ["#3b82f6", "#06b6d4"] },
    { id: "pink", name: "Neon Pink", colors: ["#ec4899", "#f43f5e"] },
];

const PreferenceRow = ({ title, description, checked, onChange }) => (
    <div className="flex items-center justify-between gap-4 py-5 border-b border-white/[0.06] last:border-0">
        <div>
            <h3 className="text-sm font-semibold">{title}</h3>
            <p className="text-xs text-slate-500 mt-1">{description}</p>
        </div>

        <button
            type="button"
            role="switch"
            aria-checked={checked}
            onClick={onChange}
            className={`relative w-12 h-6 shrink-0 rounded-full transition-all duration-300 ${checked
                    ? "bg-gradient-to-r from-violet-600 to-purple-500"
                    : "bg-slate-600"
                }`}
        >
            <span
                className={`absolute top-1 w-4 h-4 bg-white rounded-full transition-all duration-300 ${checked ? "left-7" : "left-1"
                    }`}
            />
        </button>
    </div>
);

function Settings() {
    const [activeTab, setActiveTab] = useState("Profile");

    const [profile, setProfile] = useState(() =>
        readStorage("codevanta-profile", {
            name: "Swagatika",
            email: "swagatika@example.com",
            role: "AI & DS Developer",
        })
    );

    const [preferences, setPreferences] = useState(() =>
        readStorage("codevanta-preferences", {
            emailNotifications: true,
            securityAlerts: true,
            weeklyReports: false,
            aiSuggestions: true,
            darkMode: true,
            compactView: false,
        })
    );

    const [accent, setAccent] = useState(() =>
        readStorage("codevanta-accent", "purple")
    );

    const [avatar, setAvatar] = useState(() =>
        readStorage("codevanta-avatar", "")
    );

    const [saved, setSaved] = useState(false);
    const [passwordOpen, setPasswordOpen] = useState(false);
    const [twoFactorOpen, setTwoFactorOpen] = useState(false);

    const [twoFactorEnabled, setTwoFactorEnabled] = useState(() =>
        readStorage("codevanta-two-factor-demo", false)
    );

    const [verificationCode, setVerificationCode] = useState("");

    const [passwords, setPasswords] = useState({
        current: "",
        next: "",
        confirm: "",
    });

    const [showPasswords, setShowPasswords] = useState(false);
    const [passwordMessage, setPasswordMessage] = useState("");
    const [twoFactorMessage, setTwoFactorMessage] = useState("");

    const avatarInputRef = useRef(null);

    const tabs = [
        { name: "Profile", icon: User },
        { name: "Notifications", icon: Bell },
        { name: "Appearance", icon: Palette },
        { name: "Security", icon: Shield },
        { name: "Integrations", icon: FaGithub },
    ];

    // Apply appearance settings across the application.
    useEffect(() => {
        document.documentElement.dataset.theme =
            preferences.darkMode ? "dark" : "light";

        document.documentElement.dataset.accent = accent;

        document.documentElement.dataset.compact =
            preferences.compactView ? "true" : "false";

        localStorage.setItem(
            "codevanta-preferences",
            JSON.stringify(preferences)
        );

        localStorage.setItem("codevanta-accent", JSON.stringify(accent));
    }, [preferences, accent]);

    useEffect(() => {
        localStorage.setItem("codevanta-profile", JSON.stringify(profile));
    }, [profile]);

    useEffect(() => {
        localStorage.setItem("codevanta-avatar", JSON.stringify(avatar));
    }, [avatar]);

    useEffect(() => {
        localStorage.setItem(
            "codevanta-two-factor-demo",
            JSON.stringify(twoFactorEnabled)
        );
    }, [twoFactorEnabled]);

    const togglePreference = (key) => {
        setPreferences((prev) => ({
            ...prev,
            [key]: !prev[key],
        }));

        setSaved(false);
    };

    const handleSave = () => {
        localStorage.setItem("codevanta-profile", JSON.stringify(profile));

        localStorage.setItem(
            "codevanta-preferences",
            JSON.stringify(preferences)
        );

        localStorage.setItem("codevanta-accent", JSON.stringify(accent));

        setSaved(true);
        setTimeout(() => setSaved(false), 2500);
    };

    const handleAvatarChange = (event) => {
        const file = event.target.files?.[0];

        if (!file) return;

        if (!file.type.startsWith("image/")) {
            alert("Please select an image file.");
            return;
        }

        if (file.size > 3 * 1024 * 1024) {
            alert("Please choose an image smaller than 3 MB.");
            return;
        }

        const reader = new FileReader();
        reader.onload = () => setAvatar(reader.result);
        reader.readAsDataURL(file);

        event.target.value = "";
    };

    const handlePasswordSubmit = (event) => {
        event.preventDefault();
        setPasswordMessage("");

        if (!passwords.current || !passwords.next || !passwords.confirm) {
            setPasswordMessage("Please fill in all password fields.");
            return;
        }

        if (passwords.next.length < 8) {
            setPasswordMessage(
                "New password must contain at least 8 characters."
            );
            return;
        }

        if (passwords.next !== passwords.confirm) {
            setPasswordMessage("The new passwords do not match.");
            return;
        }

        setPasswordMessage(
            "Frontend demo only: connect the password API to update your real password."
        );
    };

    const handleTwoFactorSubmit = () => {
        if (verificationCode.trim().length !== 6) {
            setTwoFactorMessage("Enter a 6-digit verification code.");
            return;
        }

        setTwoFactorEnabled(true);

        setTwoFactorMessage(
            "Demo enabled. Real two-factor authentication requires backend setup."
        );

        setVerificationCode("");
    };

    return (
        <AppLayout>
            <div className="settings-page w-full text-white">
                <div className="settings-glow settings-glow-one" />
                <div className="settings-glow settings-glow-two" />

                <div className="relative z-10 max-w-7xl mx-auto">
                    {/* Header */}
                    <div className="mb-8">
                        <div className="flex items-center gap-3 mb-2">
                            <div className="p-2.5 rounded-xl bg-purple-500/15 border border-purple-500/20">
                                <SettingsIcon className="w-6 h-6 text-purple-400" />
                            </div>

                            <h1 className="text-3xl font-bold">Settings</h1>
                        </div>

                        <p className="text-slate-400 text-sm ml-1">
                            Manage your account, preferences and application settings.
                        </p>
                    </div>

                    <div className="grid grid-cols-1 lg:grid-cols-[260px_1fr] gap-6">
                        {/* Sidebar */}
                        <div className="settings-panel rounded-2xl p-4 h-fit">
                            <p className="text-[10px] uppercase tracking-[2px] text-slate-500 font-bold px-3 mb-4">
                                Preferences
                            </p>

                            <div className="space-y-1">
                                {tabs.map((tab) => {
                                    const Icon = tab.icon;
                                    const isActive = activeTab === tab.name;

                                    return (
                                        <button
                                            key={tab.name}
                                            onClick={() => setActiveTab(tab.name)}
                                            className={`settings-tab w-full flex items-center justify-between px-4 py-3 rounded-xl text-sm transition-all ${isActive
                                                    ? "settings-tab-active"
                                                    : "text-slate-400 hover:bg-white/[0.04] hover:text-white"
                                                }`}
                                        >
                                            <span className="flex items-center gap-3">
                                                <Icon size={17} />
                                                {tab.name}
                                            </span>

                                            {isActive && <ChevronRight size={16} />}
                                        </button>
                                    );
                                })}
                            </div>

                            <div className="mt-7 p-4 rounded-xl bg-gradient-to-br from-purple-600/15 to-blue-600/10 border border-purple-500/15">
                                <Sparkles className="text-purple-400 mb-3" size={20} />

                                <h3 className="text-sm font-semibold">
                                    CodeVanta Pro
                                </h3>

                                <p className="text-xs text-slate-400 mt-1 leading-relaxed">
                                    Unlock advanced AI reviews and deeper repository insights.
                                </p>

                                <button
                                    type="button"
                                    className="text-xs text-purple-300 font-semibold mt-3 hover:text-purple-200"
                                >
                                    Explore Pro →
                                </button>
                            </div>
                        </div>

                        {/* Main Content */}
                        <div className="settings-panel rounded-2xl p-6 md:p-8">
                            {/* Profile */}
                            {activeTab === "Profile" && (
                                <>
                                    <h2 className="text-xl font-bold">
                                        Profile Settings
                                    </h2>

                                    <p className="text-sm text-slate-500 mt-1 mb-7">
                                        Update your personal account information.
                                    </p>

                                    <div className="flex items-center gap-5 mb-8 p-5 rounded-xl bg-white/[0.025] border border-white/[0.06]">
                                        <div className="w-16 h-16 rounded-2xl overflow-hidden bg-gradient-to-br from-purple-600 to-blue-600 flex items-center justify-center text-2xl font-bold shrink-0">
                                            {avatar ? (
                                                <img
                                                    src={avatar}
                                                    alt="Profile avatar"
                                                    className="w-full h-full object-cover"
                                                />
                                            ) : (
                                                profile.name?.charAt(0)?.toUpperCase() || "U"
                                            )}
                                        </div>

                                        <div>
                                            <h3 className="font-semibold">
                                                {profile.name}
                                            </h3>

                                            <p className="text-xs text-slate-500 mt-1">
                                                {profile.role}
                                            </p>

                                            <input
                                                ref={avatarInputRef}
                                                type="file"
                                                accept="image/*"
                                                onChange={handleAvatarChange}
                                                className="hidden"
                                            />

                                            <button
                                                type="button"
                                                onClick={() => avatarInputRef.current?.click()}
                                                className="text-xs text-purple-400 mt-2 flex items-center gap-1 hover:text-purple-300"
                                            >
                                                <Camera size={13} />
                                                Change avatar
                                            </button>
                                        </div>
                                    </div>

                                    <div className="grid grid-cols-1 md:grid-cols-2 gap-5">
                                        <div>
                                            <label className="text-xs text-slate-400 mb-2 block">
                                                Full Name
                                            </label>

                                            <input
                                                value={profile.name}
                                                onChange={(e) => {
                                                    setProfile({
                                                        ...profile,
                                                        name: e.target.value,
                                                    });
                                                    setSaved(false);
                                                }}
                                                className="settings-input"
                                            />
                                        </div>

                                        <div>
                                            <label className="text-xs text-slate-400 mb-2 block">
                                                Email Address
                                            </label>

                                            <input
                                                type="email"
                                                value={profile.email}
                                                onChange={(e) => {
                                                    setProfile({
                                                        ...profile,
                                                        email: e.target.value,
                                                    });
                                                    setSaved(false);
                                                }}
                                                className="settings-input"
                                            />
                                        </div>

                                        <div className="md:col-span-2">
                                            <label className="text-xs text-slate-400 mb-2 block">
                                                Role
                                            </label>

                                            <input
                                                value={profile.role}
                                                onChange={(e) => {
                                                    setProfile({
                                                        ...profile,
                                                        role: e.target.value,
                                                    });
                                                    setSaved(false);
                                                }}
                                                className="settings-input"
                                            />
                                        </div>
                                    </div>
                                </>
                            )}

                            {/* Notifications */}
                            {activeTab === "Notifications" && (
                                <>
                                    <h2 className="text-xl font-bold">
                                        Notification Settings
                                    </h2>

                                    <p className="text-sm text-slate-500 mt-1 mb-7">
                                        Choose which updates you want to receive.
                                    </p>

                                    <PreferenceRow
                                        title="Email Notifications"
                                        description="Receive important updates through email."
                                        checked={preferences.emailNotifications}
                                        onChange={() =>
                                            togglePreference("emailNotifications")
                                        }
                                    />

                                    <PreferenceRow
                                        title="Security Alerts"
                                        description="Get notified about security issues in your repositories."
                                        checked={preferences.securityAlerts}
                                        onChange={() =>
                                            togglePreference("securityAlerts")
                                        }
                                    />

                                    <PreferenceRow
                                        title="Weekly Reports"
                                        description="Receive a weekly summary of repository activity."
                                        checked={preferences.weeklyReports}
                                        onChange={() =>
                                            togglePreference("weeklyReports")
                                        }
                                    />

                                    <PreferenceRow
                                        title="AI Suggestions"
                                        description="Get notified when CodeVanta discovers useful improvements."
                                        checked={preferences.aiSuggestions}
                                        onChange={() =>
                                            togglePreference("aiSuggestions")
                                        }
                                    />

                                    <PreferenceRow
                                        title="Dark Mode"
                                        description="Use the dark interface across the application."
                                        checked={preferences.darkMode}
                                        onChange={() =>
                                            togglePreference("darkMode")
                                        }
                                    />

                                    <PreferenceRow
                                        title="Compact View"
                                        description="Use a more compact layout to fit more information."
                                        checked={preferences.compactView}
                                        onChange={() =>
                                            togglePreference("compactView")
                                        }
                                    />
                                </>
                            )}

                            {/* Appearance */}
                            {activeTab === "Appearance" && (
                                <>
                                    <h2 className="text-xl font-bold">
                                        Appearance
                                    </h2>

                                    <p className="text-sm text-slate-500 mt-1 mb-7">
                                        Customize how CodeVanta looks on your screen.
                                    </p>

                                    <PreferenceRow
                                        title="Dark Mode"
                                        description="Use the dark interface across the application."
                                        checked={preferences.darkMode}
                                        onChange={() =>
                                            togglePreference("darkMode")
                                        }
                                    />

                                    <PreferenceRow
                                        title="Compact View"
                                        description="Use a more compact layout to fit more information."
                                        checked={preferences.compactView}
                                        onChange={() =>
                                            togglePreference("compactView")
                                        }
                                    />

                                    <div className="mt-8">
                                        <h3 className="text-sm font-semibold mb-2">
                                            Accent Theme
                                        </h3>

                                        <p className="text-xs text-slate-500 mb-5">
                                            Choose an accent colour for your application.
                                        </p>

                                        <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                                            {ACCENTS.map((item) => (
                                                <button
                                                    type="button"
                                                    key={item.id}
                                                    onClick={() => {
                                                        setAccent(item.id);
                                                        setSaved(false);
                                                    }}
                                                    className={`flex items-center gap-3 p-3 rounded-xl border transition-all ${accent === item.id
                                                            ? "border-purple-400 bg-purple-500/10"
                                                            : "border-white/10 hover:border-white/30"
                                                        }`}
                                                >
                                                    <span
                                                        className="w-8 h-8 rounded-lg shrink-0"
                                                        style={{
                                                            background: `linear-gradient(135deg, ${item.colors[0]}, ${item.colors[1]})`,
                                                        }}
                                                    />

                                                    <span className="text-xs font-semibold">
                                                        {item.name}
                                                    </span>

                                                    {accent === item.id && (
                                                        <Check
                                                            size={15}
                                                            className="ml-auto text-purple-400"
                                                        />
                                                    )}
                                                </button>
                                            ))}
                                        </div>
                                    </div>

                                    <div className="mt-7 p-4 rounded-xl border border-white/10 bg-white/[0.025] flex items-center gap-3">
                                        {preferences.darkMode ? (
                                            <Moon
                                                size={19}
                                                className="text-purple-400"
                                            />
                                        ) : (
                                            <Sun
                                                size={19}
                                                className="text-amber-500"
                                            />
                                        )}

                                        <div>
                                            <p className="text-sm font-semibold">
                                                {preferences.darkMode
                                                    ? "Dark appearance"
                                                    : "Bright appearance"}
                                            </p>

                                            <p className="text-xs text-slate-500 mt-1">
                                                Your appearance preferences are applied across the app.
                                            </p>
                                        </div>
                                    </div>
                                </>
                            )}

                            {/* Security */}
                            {activeTab === "Security" && (
                                <>
                                    <h2 className="text-xl font-bold">
                                        Security & Privacy
                                    </h2>

                                    <p className="text-sm text-slate-500 mt-1 mb-7">
                                        Manage your account security.
                                    </p>

                                    <div className="space-y-4">
                                        <div className="settings-row">
                                            <div className="flex items-center gap-4">
                                                <div className="p-3 rounded-xl bg-purple-500/10">
                                                    <Lock
                                                        className="text-purple-400"
                                                        size={20}
                                                    />
                                                </div>

                                                <div>
                                                    <h3 className="text-sm font-semibold">
                                                        Password
                                                    </h3>

                                                    <p className="text-xs text-slate-500 mt-1">
                                                        Change your account password.
                                                    </p>
                                                </div>
                                            </div>

                                            <button
                                                onClick={() => {
                                                    setPasswordOpen(true);
                                                    setPasswordMessage("");
                                                }}
                                                className="text-xs text-purple-400 hover:text-purple-300"
                                            >
                                                Change
                                            </button>
                                        </div>

                                        <div className="settings-row">
                                            <div className="flex items-center gap-4">
                                                <div className="p-3 rounded-xl bg-blue-500/10">
                                                    <Shield
                                                        className="text-blue-400"
                                                        size={20}
                                                    />
                                                </div>

                                                <div>
                                                    <h3 className="text-sm font-semibold">
                                                        Two-Factor Authentication
                                                    </h3>

                                                    <p className="text-xs text-slate-500 mt-1">
                                                        Add another layer of account protection.
                                                    </p>

                                                    <p
                                                        className={`text-xs mt-2 ${twoFactorEnabled
                                                                ? "text-emerald-400"
                                                                : "text-slate-500"
                                                            }`}
                                                    >
                                                        {twoFactorEnabled
                                                            ? "Enabled (frontend demo)"
                                                            : "Not enabled"}
                                                    </p>
                                                </div>
                                            </div>

                                            <button
                                                onClick={() => {
                                                    setTwoFactorOpen(true);
                                                    setTwoFactorMessage("");
                                                }}
                                                className={`text-xs px-4 py-2 rounded-lg border ${twoFactorEnabled
                                                        ? "border-red-500/30 text-red-400 hover:bg-red-500/10"
                                                        : "border-purple-500/30 text-purple-300 hover:bg-purple-500/10"
                                                    }`}
                                            >
                                                {twoFactorEnabled ? "Disable" : "Enable"}
                                            </button>
                                        </div>

                                        <div className="settings-row">
                                            <div className="flex items-center gap-4">
                                                <div className="p-3 rounded-xl bg-purple-500/10">
                                                    <Mail
                                                        className="text-purple-400"
                                                        size={20}
                                                    />
                                                </div>

                                                <div>
                                                    <h3 className="text-sm font-semibold">
                                                        Login Email
                                                    </h3>

                                                    <p className="text-xs text-slate-500 mt-1">
                                                        {profile.email}
                                                    </p>
                                                </div>
                                            </div>

                                            <Check
                                                className="text-emerald-400"
                                                size={18}
                                            />
                                        </div>
                                    </div>
                                </>
                            )}

                            {/* Integrations */}
                            {activeTab === "Integrations" && (
                                <>
                                    <h2 className="text-xl font-bold">
                                        Connected Integrations
                                    </h2>

                                    <p className="text-sm text-slate-500 mt-1 mb-7">
                                        Connect external tools to your CodeVanta workspace.
                                    </p>

                                    <div className="settings-row">
                                        <div className="flex items-center gap-4">
                                            <div className="p-3 rounded-xl bg-white/10">
                                                <FaGithub size={24} />
                                            </div>

                                            <div>
                                                <h3 className="text-sm font-semibold">
                                                    GitHub
                                                </h3>

                                                <p className="text-xs text-slate-500 mt-1">
                                                    Connect your repositories and developer activity.
                                                </p>

                                                <p className="text-xs text-amber-400 mt-2">
                                                    Backend integration pending
                                                </p>
                                            </div>
                                        </div>

                                        <button
                                            type="button"
                                            disabled
                                            title="Available after backend integration"
                                            className="px-4 py-2 rounded-lg border border-white/10 text-slate-500 text-xs cursor-not-allowed"
                                        >
                                            Coming soon
                                        </button>
                                    </div>

                                    <p className="text-xs text-slate-600 mt-5">
                                        GitHub authorization will be connected when the backend is ready.
                                    </p>
                                </>
                            )}

                            {/* Save */}
                            <div className="flex items-center justify-between gap-4 mt-9 pt-6 border-t border-white/[0.07]">
                                <span className="text-xs text-slate-500">
                                    {saved
                                        ? "Your changes have been saved."
                                        : "Remember to save your changes."}
                                </span>

                                <button
                                    onClick={handleSave}
                                    className="flex items-center gap-2 px-6 py-3 rounded-xl bg-gradient-to-r from-violet-600 to-purple-600 text-white text-sm font-semibold shadow-lg hover:scale-[1.02] transition-all"
                                >
                                    {saved ? (
                                        <Check size={16} />
                                    ) : (
                                        <Save size={16} />
                                    )}

                                    {saved ? "Saved" : "Save Changes"}
                                </button>
                            </div>
                        </div>
                    </div>

                    <p className="text-center text-xs text-slate-600 mt-8">
                        CodeVanta Settings · Version 1.0.0
                    </p>
                </div>

                {/* Change Password Modal */}
                {passwordOpen && (
                    <div className="settings-modal-backdrop">
                        <div className="settings-modal">
                            <div className="flex items-center justify-between mb-6">
                                <div>
                                    <h2 className="text-xl font-bold">
                                        Change Password
                                    </h2>

                                    <p className="text-xs text-slate-500 mt-1">
                                        Enter your current and new password.
                                    </p>
                                </div>

                                <button onClick={() => setPasswordOpen(false)}>
                                    <X size={20} />
                                </button>
                            </div>

                            <form
                                onSubmit={handlePasswordSubmit}
                                className="space-y-4"
                            >
                                {[
                                    ["current", "Current Password"],
                                    ["next", "New Password"],
                                    ["confirm", "Confirm New Password"],
                                ].map(([key, label]) => (
                                    <div key={key}>
                                        <label className="text-xs text-slate-400 block mb-2">
                                            {label}
                                        </label>

                                        <div className="relative">
                                            <input
                                                type={
                                                    showPasswords
                                                        ? "text"
                                                        : "password"
                                                }
                                                value={passwords[key]}
                                                onChange={(e) =>
                                                    setPasswords((prev) => ({
                                                        ...prev,
                                                        [key]: e.target.value,
                                                    }))
                                                }
                                                className="settings-input pr-12"
                                                placeholder={label}
                                            />

                                            <button
                                                type="button"
                                                onClick={() =>
                                                    setShowPasswords(!showPasswords)
                                                }
                                                className="absolute right-4 top-1/2 -translate-y-1/2 text-slate-400"
                                            >
                                                {showPasswords ? (
                                                    <EyeOff size={17} />
                                                ) : (
                                                    <Eye size={17} />
                                                )}
                                            </button>
                                        </div>
                                    </div>
                                ))}

                                {passwordMessage && (
                                    <p className="text-xs text-amber-400 flex gap-2">
                                        <AlertCircle size={15} />
                                        {passwordMessage}
                                    </p>
                                )}

                                <button
                                    type="submit"
                                    className="settings-primary-button w-full"
                                >
                                    <KeyRound size={16} />
                                    Validate Password Change
                                </button>

                                <p className="text-[11px] text-slate-500">
                                    This is a frontend demonstration. Actual password changes require the backend.
                                </p>
                            </form>
                        </div>
                    </div>
                )}

                {/* Two-Factor Modal */}
                {twoFactorOpen && (
                    <div className="settings-modal-backdrop">
                        <div className="settings-modal">
                            <div className="flex items-center justify-between mb-6">
                                <div>
                                    <h2 className="text-xl font-bold">
                                        Two-Factor Authentication
                                    </h2>

                                    <p className="text-xs text-slate-500 mt-1">
                                        Manage your additional security layer.
                                    </p>
                                </div>

                                <button onClick={() => setTwoFactorOpen(false)}>
                                    <X size={20} />
                                </button>
                            </div>

                            {twoFactorEnabled ? (
                                <>
                                    <div className="p-4 rounded-xl bg-emerald-500/10 border border-emerald-500/20 mb-5">
                                        <Shield
                                            className="text-emerald-400 mb-2"
                                            size={24}
                                        />

                                        <p className="text-sm font-semibold">
                                            Demo setting is enabled
                                        </p>

                                        <p className="text-xs text-slate-400 mt-1">
                                            Real authentication has not been configured on the backend.
                                        </p>
                                    </div>

                                    <button
                                        onClick={() => {
                                            setTwoFactorEnabled(false);
                                            setTwoFactorOpen(false);
                                        }}
                                        className="settings-danger-button w-full"
                                    >
                                        Disable Demo Setting
                                    </button>
                                </>
                            ) : (
                                <>
                                    <div className="p-4 rounded-xl bg-purple-500/10 border border-purple-500/20 mb-5">
                                        <Smartphone
                                            className="text-purple-400 mb-2"
                                            size={25}
                                        />

                                        <p className="text-sm font-semibold">
                                            Set up two-factor authentication
                                        </p>

                                        <p className="text-xs text-slate-400 mt-2 leading-relaxed">
                                            A real setup will require a backend-generated authenticator secret or verification code. For now, this is a frontend demonstration.
                                        </p>
                                    </div>

                                    <label className="text-xs text-slate-400 block mb-2">
                                        Demo verification code
                                    </label>

                                    <input
                                        value={verificationCode}
                                        onChange={(e) =>
                                            setVerificationCode(
                                                e.target.value
                                                    .replace(/\D/g, "")
                                                    .slice(0, 6)
                                            )
                                        }
                                        inputMode="numeric"
                                        maxLength={6}
                                        placeholder="Enter any 6 digits"
                                        className="settings-input text-center tracking-[8px]"
                                    />

                                    {twoFactorMessage && (
                                        <p className="text-xs text-amber-400 mt-3">
                                            {twoFactorMessage}
                                        </p>
                                    )}

                                    <button
                                        onClick={handleTwoFactorSubmit}
                                        className="settings-primary-button w-full mt-5"
                                    >
                                        <Shield size={16} />
                                        Enable Demo Setting
                                    </button>
                                </>
                            )}
                        </div>
                    </div>
                )}
            </div>
        </AppLayout>
    );
}

export default Settings;
