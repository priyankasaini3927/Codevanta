
import { useState } from "react";
import AppLayout from "../components/AppLayout";
import {
    Sparkles,
    Code2,
    Play,
    ShieldCheck,
    AlertTriangle,
    Bug,
    CheckCircle2,
    ChevronDown,
    Zap,
    Copy,
    FileCode2,
    Lightbulb,
} from "lucide-react";

const SAMPLE_CODE = `def calculate_average(numbers):
    total = 0
    for number in numbers:
        total += number

    average = total / len(numbers)
    return average


def get_user_data(user_id):
    query = "SELECT * FROM users WHERE id = " + user_id
    result = database.execute(query)
    return result`;

function AIReview() {
    const [repository, setRepository] = useState("EdgeGen");
    const [fileName, setFileName] = useState("analysis.py");
    const [code, setCode] = useState(SAMPLE_CODE);
    const [reviewed, setReviewed] = useState(false);
    const [loading, setLoading] = useState(false);

    const findings = [
        {
            title: "Possible division by zero",
            severity: "Critical",
            line: "6",
            type: "Bug",
            description:
                "The function divides by the length of the list without checking whether the list is empty.",
            fix: "Add a check for an empty list before performing the division.",
            suggestion: "if not numbers:\n    return 0",
        },
        {
            title: "Potential SQL injection vulnerability",
            severity: "High",
            line: "10",
            type: "Security",
            description:
                "User input is directly concatenated into an SQL query. This can allow malicious SQL injection.",
            fix: "Use parameterized queries instead of string concatenation.",
            suggestion: 'query = "SELECT * FROM users WHERE id = %s"\ndatabase.execute(query, (user_id,))',
        },
        {
            title: "Missing input validation",
            severity: "Medium",
            line: "1",
            type: "Code Quality",
            description:
                "The function does not validate the input type or handle invalid values.",
            fix: "Validate the input before processing it.",
            suggestion: "if not isinstance(numbers, list):\n    raise TypeError('Expected a list')",
        },
    ];

    const runReview = () => {
        setLoading(true);
        setReviewed(false);

        setTimeout(() => {
            setLoading(false);
            setReviewed(true);
        }, 1200);
    };

    const severityStyle = {
        Critical: "bg-red-500/10 text-red-400 border-red-500/20",
        High: "bg-orange-500/10 text-orange-400 border-orange-500/20",
        Medium: "bg-yellow-500/10 text-yellow-400 border-yellow-500/20",
        Low: "bg-blue-500/10 text-blue-400 border-blue-500/20",
    };

    return (
        <AppLayout>
            <div className="w-full text-white">
                <div className="max-w-[1500px] mx-auto">

                    {/* Header */}
                    <div className="flex flex-col lg:flex-row lg:items-center lg:justify-between gap-5 mb-8">
                        <div>
                            <div className="flex items-center gap-2 text-purple-400 text-sm mb-2">
                                <Sparkles size={16} />
                                AI-Powered Code Intelligence
                            </div>

                            <h1 className="text-3xl md:text-4xl font-bold">
                                AI Code Review
                            </h1>

                            <p className="text-gray-400 mt-2">
                                Detect bugs, security vulnerabilities and code quality issues.
                            </p>
                        </div>

                        <div className="flex items-center gap-3">
                            <div className="px-4 py-3 rounded-xl bg-purple-500/10 border border-purple-500/20 text-purple-300 text-sm flex items-center gap-2">
                                <Zap size={16} />
                                AI Engine
                                <span className="w-2 h-2 rounded-full bg-emerald-400" />
                            </div>
                        </div>
                    </div>

                    {/* Repository and file selection */}
                    <div className="grid grid-cols-1 md:grid-cols-2 gap-5 mb-6">
                        <div className="bg-[#111126] border border-purple-500/15 rounded-2xl p-5">
                            <label className="text-sm text-gray-400 block mb-3">
                                Select Repository
                            </label>

                            <div className="relative">
                                <select
                                    value={repository}
                                    onChange={(e) => setRepository(e.target.value)}
                                    className="w-full appearance-none bg-[#09091B] border border-purple-500/20 rounded-xl px-4 py-3 text-white outline-none focus:border-purple-400"
                                >
                                    <option>EdgeGen</option>
                                    <option>Sarvya</option>
                                    <option>GenOps</option>
                                    <option>AI-Email-Classifier</option>
                                </select>
                                <ChevronDown size={17} className="absolute right-4 top-1/2 -translate-y-1/2 text-gray-400 pointer-events-none" />
                            </div>
                        </div>

                        <div className="bg-[#111126] border border-purple-500/15 rounded-2xl p-5">
                            <label className="text-sm text-gray-400 block mb-3">
                                File Name
                            </label>

                            <div className="flex items-center gap-3 bg-[#09091B] border border-purple-500/20 rounded-xl px-4 py-3">
                                <FileCode2 size={18} className="text-purple-400" />
                                <input
                                    value={fileName}
                                    onChange={(e) => setFileName(e.target.value)}
                                    className="bg-transparent outline-none text-white w-full text-sm"
                                />
                            </div>
                        </div>
                    </div>

                    {/* Code editor */}
                    <div className="bg-[#111126] border border-purple-500/20 rounded-2xl overflow-hidden mb-7">
                        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 px-5 py-4 border-b border-purple-500/15">
                            <div className="flex items-center gap-3">
                                <Code2 size={19} className="text-purple-400" />
                                <div>
                                    <h2 className="font-semibold">Code Editor</h2>
                                    <p className="text-xs text-gray-500 mt-1">
                                        Review your source code
                                    </p>
                                </div>
                            </div>

                            <span className="text-xs text-purple-300 bg-purple-500/10 px-3 py-1.5 rounded-lg">
                                Python
                            </span>
                        </div>

                        <div className="p-4">
                            <textarea
                                value={code}
                                onChange={(e) => {
                                    setCode(e.target.value);
                                    setReviewed(false);
                                }}
                                spellCheck="false"
                                className="w-full min-h-[330px] resize-y bg-[#09091B] border border-purple-500/10 rounded-xl p-5 text-sm text-purple-100 font-mono leading-7 outline-none focus:border-purple-500/40"
                                placeholder="Paste your code here..."
                            />
                        </div>

                        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4 px-5 py-4 border-t border-purple-500/15">
                            <span className="text-xs text-gray-500">
                                {code.split("\n").length} lines of code
                            </span>

                            <button
                                onClick={runReview}
                                disabled={loading || !code.trim()}
                                className="flex items-center justify-center gap-2 px-6 py-3 rounded-xl bg-gradient-to-r from-purple-600 to-blue-600 hover:from-purple-500 hover:to-blue-500 disabled:opacity-50 font-semibold text-sm shadow-lg shadow-purple-900/30 transition"
                            >
                                {loading ? (
                                    <>
                                        <Sparkles size={17} className="animate-pulse" />
                                        Analyzing Code...
                                    </>
                                ) : (
                                    <>
                                        <Play size={17} />
                                        Run AI Review
                                    </>
                                )}
                            </button>
                        </div>
                    </div>

                    {/* Initial state */}
                    {!reviewed && !loading && (
                        <div className="bg-[#111126] border border-purple-500/15 rounded-2xl p-10 text-center">
                            <div className="w-16 h-16 mx-auto rounded-2xl bg-purple-500/10 flex items-center justify-center mb-5">
                                <Sparkles size={30} className="text-purple-400" />
                            </div>
                            <h2 className="text-xl font-semibold">
                                Ready to Analyze Your Code?
                            </h2>
                            <p className="text-gray-400 text-sm mt-2 max-w-lg mx-auto">
                                Select a repository, review the code and run AI analysis to discover potential bugs and improvements.
                            </p>
                        </div>
                    )}

                    {/* Review results */}
                    {reviewed && (
                        <div className="space-y-6">

                            <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
                                <div>
                                    <h2 className="text-2xl font-bold">
                                        Review Results
                                    </h2>
                                    <p className="text-gray-400 text-sm mt-1">
                                        Analysis for {repository} / {fileName}
                                    </p>
                                </div>

                                <span className="text-xs text-amber-300 bg-amber-500/10 border border-amber-500/20 px-3 py-2 rounded-lg">
                                    Sample analysis
                                </span>
                            </div>

                            {/* Quality score */}
                            <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-5">
                                <div className="bg-[#111126] border border-purple-500/20 rounded-2xl p-5">
                                    <p className="text-gray-400 text-sm">Code Quality Score</p>
                                    <h2 className="text-4xl font-bold text-purple-300 mt-3">72<span className="text-xl text-gray-500">/100</span></h2>
                                    <p className="text-xs text-gray-500 mt-2">Needs improvement</p>
                                </div>

                                <div className="bg-[#111126] border border-purple-500/15 rounded-2xl p-5">
                                    <p className="text-gray-400 text-sm">Total Findings</p>
                                    <h2 className="text-4xl font-bold mt-3">3</h2>
                                    <p className="text-xs text-gray-500 mt-2">Detected in this file</p>
                                </div>

                                <div className="bg-[#111126] border border-red-500/20 rounded-2xl p-5">
                                    <p className="text-gray-400 text-sm">Critical / High</p>
                                    <h2 className="text-4xl font-bold text-red-400 mt-3">2</h2>
                                    <p className="text-xs text-gray-500 mt-2">Require attention</p>
                                </div>

                                <div className="bg-[#111126] border border-emerald-500/20 rounded-2xl p-5">
                                    <p className="text-gray-400 text-sm">Analysis Status</p>
                                    <h2 className="text-2xl font-bold text-emerald-400 mt-4">Complete</h2>
                                    <p className="text-xs text-gray-500 mt-2">Review finished</p>
                                </div>
                            </div>

                            {/* Findings */}
                            <div className="bg-[#111126] border border-purple-500/15 rounded-2xl overflow-hidden">
                                <div className="p-5 border-b border-purple-500/10">
                                    <h3 className="text-xl font-semibold">Detected Issues</h3>
                                    <p className="text-sm text-gray-500 mt-1">
                                        Review the findings and suggested fixes below
                                    </p>
                                </div>

                                <div className="divide-y divide-purple-500/10">
                                    {findings.map((finding, index) => (
                                        <div key={index} className="p-5 md:p-6">
                                            <div className="flex flex-wrap items-center gap-2 mb-3">
                                                <span className={`text-xs px-3 py-1 rounded-md border ${severityStyle[finding.severity]}`}>
                                                    {finding.severity}
                                                </span>
                                                <span className="text-xs text-gray-500">{finding.type}</span>
                                                <span className="text-xs text-purple-400">Line {finding.line}</span>
                                            </div>

                                            <h4 className="font-semibold text-white mb-2">
                                                {finding.title}
                                            </h4>

                                            <p className="text-sm text-gray-400 leading-relaxed">
                                                {finding.description}
                                            </p>

                                            <div className="mt-4 bg-purple-500/[0.06] border border-purple-500/10 rounded-xl p-4">
                                                <div className="flex items-center gap-2 text-purple-300 text-sm font-medium mb-2">
                                                    <Lightbulb size={16} />
                                                    Suggested Fix
                                                </div>
                                                <p className="text-sm text-gray-400 mb-3">
                                                    {finding.fix}
                                                </p>
                                                <pre className="text-xs text-emerald-300 bg-[#09091B] p-3 rounded-lg overflow-x-auto whitespace-pre-wrap">
                                                    {finding.suggestion}
                                                </pre>
                                                <button
                                                    onClick={() => navigator.clipboard?.writeText(finding.suggestion)}
                                                    className="mt-3 flex items-center gap-2 text-xs text-purple-300 hover:text-white"
                                                >
                                                    <Copy size={14} />
                                                    Copy suggestion
                                                </button>
                                            </div>
                                        </div>
                                    ))}
                                </div>
                            </div>

                            {/* Summary */}
                            <div className="bg-gradient-to-r from-purple-900/30 to-blue-900/20 border border-purple-500/20 rounded-2xl p-6">
                                <div className="flex items-center gap-3 mb-3">
                                    <ShieldCheck className="text-purple-300" size={22} />
                                    <h3 className="font-semibold text-lg">AI Review Summary</h3>
                                </div>
                                <p className="text-sm text-gray-300 leading-relaxed">
                                    Three potential issues were identified in this sample review. Address the SQL injection risk and empty-input handling first, then improve input validation. These results are demonstration data and are not generated by a live AI model yet.
                                </p>
                            </div>

                        </div>
                    )}

                    <div className="mt-6 flex items-center gap-2 text-xs text-gray-500">
                        <Sparkles size={14} className="text-purple-400" />
                        This page currently uses demonstration results. Live AI code analysis will be integrated with the backend later.
                    </div>

                </div>
            </div>
        </AppLayout>
    );
}

export default AIReview;
