
import { useNavigate } from "react-router-dom";
import { ArrowLeft, Sparkles } from "lucide-react";

function Placeholder({ title }) {
    const navigate = useNavigate();

    return (
        <div className="flex min-h-screen items-center justify-center bg-[#05051b] bg-[radial-gradient(circle_at_50%_40%,#26066b_0%,transparent_45%)] px-4 text-white">
            <div className="w-full max-w-lg rounded-2xl border border-violet-500/30 bg-[#100d32]/90 p-10 text-center shadow-[0_0_30px_rgba(109,40,217,0.2)]">
                <div className="mx-auto mb-6 grid h-16 w-16 place-items-center rounded-2xl bg-violet-600/20">
                    <Sparkles className="h-8 w-8 text-violet-400" />
                </div>

                <h1 className="text-3xl font-bold">{title}</h1>

                <p className="mt-3 text-indigo-300">
                    This section is under development. Stay tuned!
                </p>

                <button
                    onClick={() => navigate("/dashboard")}
                    className="mx-auto mt-8 flex items-center gap-2 rounded-xl bg-gradient-to-r from-[#6a00ff] to-[#0a7cff] px-6 py-3 text-sm font-semibold shadow-lg transition hover:brightness-110"
                >
                    <ArrowLeft className="h-4 w-4" />
                    Back to Dashboard
                </button>
            </div>
        </div>
    );
}

export default Placeholder;
