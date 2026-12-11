
import React, { useState } from "react";
import { Link } from "react-router-dom";
import {
    User,
    Mail,
    Lock,
    ArrowRight,
    Eye,
    EyeOff,
    Sparkles,
} from "lucide-react";

export default function Signup() {
    const [showPassword, setShowPassword] = useState(false);
    const [showConfirmPassword, setShowConfirmPassword] = useState(false);

    return (
        <main className="relative flex min-h-screen items-center justify-center overflow-hidden bg-[#050516] px-5 py-12 text-white">

            {/* Background glow */}
            <div className="absolute -left-32 top-10 h-96 w-96 rounded-full bg-purple-700/30 blur-[120px]" />
            <div className="absolute -right-32 bottom-0 h-96 w-96 rounded-full bg-blue-700/30 blur-[120px]" />

            {/* Background grid */}
            <div
                className="absolute inset-0 opacity-[0.08]"
                style={{
                    backgroundImage:
                        "linear-gradient(rgba(168,85,247,.5) 1px, transparent 1px), linear-gradient(90deg, rgba(168,85,247,.5) 1px, transparent 1px)",
                    backgroundSize: "50px 50px",
                }}
            />

            {/* Signup card */}
            <div className="relative z-10 w-full max-w-md rounded-3xl border border-violet-400/20 bg-[#0c0b24]/90 p-8 shadow-[0_0_60px_rgba(124,58,237,.18)] backdrop-blur-xl sm:p-10">

                {/* Logo and heading */}
                <div className="mb-7 text-center">
                    <Link to="/" className="inline-flex items-center gap-2">
                        <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-gradient-to-br from-violet-600 to-blue-600 shadow-[0_0_25px_rgba(124,58,237,.5)]">
                            <svg
                                width="25"
                                height="25"
                                viewBox="0 0 24 24"
                                fill="currentColor"
                                aria-label="GitHub"
                            >
                                <path d="M12 .9a11.1 11.1 0 0 0-3.51 21.63c.55.1.76-.24.76-.54v-2.1c-3.1.68-3.76-1.32-3.76-1.32-.5-1.3-1.24-1.65-1.24-1.65-1.02-.7.08-.69.08-.69 1.13.08 1.72 1.16 1.72 1.16 1 .1.75 2.06 3.25 1.56.1-.73.4-1.22.7-1.5-2.48-.28-5.08-1.24-5.08-5.52 0-1.22.44-2.21 1.16-2.99-.12-.29-.5-1.42.11-2.95 0 0 .95-.3 3.05 1.14a10.6 10.6 0 0 1 5.55 0c2.1-1.44 3.04-1.14 3.04-1.14.61 1.53.23 2.66.12 2.95.72.78 1.15 1.77 1.15 2.99 0 4.29-2.6 5.24-5.09 5.52.4.35.75 1.03.75 2.08v3.08c0 .3.2.65.76.54A11.1 11.1 0 0 0 12 .9Z" />
                            </svg>
                        </div>

                        <span className="text-2xl font-black tracking-tight">
                            Code<span className="bg-gradient-to-r from-violet-400 to-blue-400 bg-clip-text text-transparent">Vanta</span>
                        </span>
                    </Link>

                    <div className="mt-7 inline-flex items-center gap-2 rounded-full border border-violet-400/30 bg-violet-500/10 px-4 py-2 text-xs font-semibold text-violet-300">
                        <Sparkles size={14} />
                        AI-Powered Code Intelligence
                    </div>

                    <h1 className="mt-5 text-3xl font-black">
                        Create Your Account
                    </h1>

                    <p className="mt-2 text-sm text-gray-400">
                        Join CodeVanta and make your repositories smarter.
                    </p>
                </div>

                {/* Signup form */}
                <form onSubmit={(e) => e.preventDefault()}>

                    {/* Full Name */}
                    <div className="mb-4">
                        <label className="mb-2 block text-sm font-semibold text-gray-300">
                            Full Name
                        </label>

                        <div className="flex items-center rounded-xl border border-white/10 bg-[#08081b] px-4 transition focus-within:border-violet-400/70">
                            <User size={18} className="text-violet-400" />

                            <input
                                type="text"
                                placeholder="Enter your full name"
                                required
                                className="w-full bg-transparent px-3 py-4 text-sm text-white outline-none placeholder:text-gray-500"
                            />
                        </div>
                    </div>

                    {/* Email */}
                    <div className="mb-4">
                        <label className="mb-2 block text-sm font-semibold text-gray-300">
                            Email Address
                        </label>

                        <div className="flex items-center rounded-xl border border-white/10 bg-[#08081b] px-4 transition focus-within:border-violet-400/70">
                            <Mail size={18} className="text-violet-400" />

                            <input
                                type="email"
                                placeholder="Enter your email"
                                required
                                className="w-full bg-transparent px-3 py-4 text-sm text-white outline-none placeholder:text-gray-500"
                            />
                        </div>
                    </div>

                    {/* Password */}
                    <div className="mb-4">
                        <label className="mb-2 block text-sm font-semibold text-gray-300">
                            Password
                        </label>

                        <div className="flex items-center rounded-xl border border-white/10 bg-[#08081b] px-4 transition focus-within:border-violet-400/70">
                            <Lock size={18} className="text-violet-400" />

                            <input
                                type={showPassword ? "text" : "password"}
                                placeholder="Create a password"
                                required
                                minLength={8}
                                className="w-full bg-transparent px-3 py-4 text-sm text-white outline-none placeholder:text-gray-500"
                            />

                            <button
                                type="button"
                                onClick={() => setShowPassword(!showPassword)}
                                className="text-gray-400 hover:text-white"
                            >
                                {showPassword ? <EyeOff size={18} /> : <Eye size={18} />}
                            </button>
                        </div>
                    </div>

                    {/* Confirm Password */}
                    <div className="mb-6">
                        <label className="mb-2 block text-sm font-semibold text-gray-300">
                            Confirm Password
                        </label>

                        <div className="flex items-center rounded-xl border border-white/10 bg-[#08081b] px-4 transition focus-within:border-violet-400/70">
                            <Lock size={18} className="text-violet-400" />

                            <input
                                type={showConfirmPassword ? "text" : "password"}
                                placeholder="Confirm your password"
                                required
                                minLength={8}
                                className="w-full bg-transparent px-3 py-4 text-sm text-white outline-none placeholder:text-gray-500"
                            />

                            <button
                                type="button"
                                onClick={() => setShowConfirmPassword(!showConfirmPassword)}
                                className="text-gray-400 hover:text-white"
                            >
                                {showConfirmPassword ? <EyeOff size={18} /> : <Eye size={18} />}
                            </button>
                        </div>
                    </div>

                    {/* Create Account */}
                    <button
                        type="submit"
                        className="flex w-full items-center justify-center gap-2 rounded-xl bg-gradient-to-r from-violet-600 via-purple-600 to-blue-600 py-4 font-bold shadow-[0_0_25px_rgba(124,58,237,.35)] transition hover:-translate-y-1 hover:shadow-[0_0_35px_rgba(124,58,237,.55)]"
                    >
                        Create Account
                        <ArrowRight size={18} />
                    </button>

                </form>

                {/* Login link */}
                <p className="mt-7 text-center text-sm text-gray-400">
                    Already have an account?{" "}
                    <Link
                        to="/login"
                        onClick={(e) => {
                            e.preventDefault();
                            window.dispatchEvent(
                                new CustomEvent("glass-transition", {
                                    detail: { to: "/login" },
                                })
                            );
                        }}
                        className="font-bold text-violet-400 transition hover:text-fuchsia-300"
                    >
                        Login
                    </Link>
                </p>

                <div className="mt-7 border-t border-white/10 pt-5 text-center">
                    <Link
                        to="/"
                        className="text-xs font-medium text-gray-500 transition hover:text-violet-300"
                    >
                        ← Back to Home
                    </Link>
                </div>
            </div>
        </main>
    );
}
