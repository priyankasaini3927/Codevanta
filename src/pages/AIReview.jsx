
import { useMemo, useState } from "react";
import AppLayout from "../components/AppLayout";
import {
    Sparkles,
    Code2,
    FileCode2,
    Search,
    AlertTriangle,
    ShieldAlert,
    CheckCircle2,
    ChevronDown,
    ChevronUp,
    Copy,
    Check,
    Clock,
    GitBranch,
    RefreshCw,
    Play,
    X,
    Info,
    Bug,
    ShieldCheck,
    Zap,
    Filter,
} from "lucide-react";

const LANGUAGE_EXTENSIONS = {
    Python: ".py",
    JavaScript: ".js",
    TypeScript: ".ts",
    Java: ".java",
    "C++": ".cpp",
    Go: ".go",
};

const EXTENSION_LANGUAGES = {
    py: "Python",
    js: "JavaScript",
    jsx: "JavaScript",
    mjs: "JavaScript",
    cjs: "JavaScript",
    ts: "TypeScript",
    tsx: "TypeScript",
    java: "Java",
    cpp: "C++",
    cc: "C++",
    cxx: "C++",
    go: "Go",
};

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

const INITIAL_FINDINGS = [
    {
        id: 1,
        title: "Possible division by zero",
        severity: "Critical",
        category: "Bug",
        line: 6,
        description:
            "The function divides total by the length of the numbers list without checking whether the list is empty. An empty list will cause a ZeroDivisionError.",
        suggestion:
            "Check whether the list is empty before performing the division.",
        suggestedCode: `def calculate_average(numbers):
    if not numbers:
        return 0

    total = sum(numbers)
    return total / len(numbers)`,
    },
    {
        id: 2,
        title: "Potential SQL injection",
        severity: "High",
        category: "Security",
        line: 11,
        description:
            "User-controlled input is directly concatenated into an SQL query. An attacker could manipulate the query and potentially access or modify database information.",
        suggestion:
            "Use parameterized queries instead of concatenating user input into SQL statements.",
        suggestedCode: `def get_user_data(user_id):
    query = "SELECT * FROM users WHERE id = %s"
    result = database.execute(query, (user_id,))
    return result`,
    },
    {
        id: 3,
        title: "Missing input validation",
        severity: "Medium",
        category: "Code Quality",
        line: 1,
        description:
            "The function does not validate its input. It assumes that numbers is a valid collection containing numeric values.",
        suggestion:
            "Validate the input before processing it.",
        suggestedCode: `def calculate_average(numbers):
    if not isinstance(numbers, list):
        raise TypeError("Expected a list")

    if not numbers:
        return 0

    if not all(isinstance(n, (int, float)) for n in numbers):
        raise ValueError("All values must be numeric")

    return sum(numbers) / len(numbers)`,
    },
];

const SAMPLE_HISTORY = [
    {
        id: 1,
        file: "analysis.py",
        repository: "EdgeGen",
        date: "Today",
        score: 72,
        findings: 3,
    },
    {
        id: 2,
        file: "auth_service.py",
        repository: "EdgeGen",
        date: "Yesterday",
        score: 88,
        findings: 2,
    },
    {
        id: 3,
        file: "database.py",
        repository: "EdgeGen",
        date: "2 days ago",
        score: 94,
        findings: 1,
    },
];

function detectLanguageFromFilename(filename) {
    const extension = filename.split(".").pop()?.toLowerCase();
    return EXTENSION_LANGUAGES[extension] || null;
}

function changeFileExtension(filename, language) {
    const extension = LANGUAGE_EXTENSIONS[language];

    if (!filename.trim()) {
        return `untitled${extension}`;
    }

    const lastDot = filename.lastIndexOf(".");
    const baseName =
        lastDot > 0 ? filename.substring(0, lastDot) : filename;

    return `${baseName}${extension}`;
}

/*
 * This is a lightweight heuristic, not a real compiler or parser.
 * It only detects strong language-specific syntax patterns.
 */
function detectCodeLanguage(source) {
    const code = source.trim();

    if (!code) return null;

    const patterns = [
        {
            language: "Python",
            regex:
                /^\s*def\s+\w+\s*\(|^\s*elif\s+|^\s*class\s+\w+.*:\s*$|^\s*print\s*\(|\bNone\b|\bself\./m,
        },
        {
            language: "Java",
            regex:
                /\bpublic\s+static\s+void\s+main\b|\bSystem\.out\.print|\bpublic\s+class\s+\w+/,
        },
        {
            language: "C++",
            regex:
                /^\s*#include\s*<|std::|std::cout|using\s+namespace\s+std/m,
        },
        {
            language: "Go",
            regex:
                /^\s*package\s+main\b|^\s*func\s+main\s*\(|fmt\.Print/m,
        },
        {
            language: "TypeScript",
            regex:
                /:\s*(string|number|boolean|void)\b|interface\s+\w+|type\s+\w+\s*=/,
        },
        {
            language: "JavaScript",
            regex:
                /\b(const|let|var)\s+\w+\s*=|\bfunction\s+\w+\s*\(|console\.log\s*\(|=>|===/,
        },
    ];

    for (const item of patterns) {
        if (item.regex.test(code)) {
            return item.language;
        }
    }

    return null;
}

function getSeverityColor(severity) {
    switch (severity) {
        case "Critical":
            return "text-red-400 bg-red-500/10 border-red-500/20";
        case "High":
            return "text-orange-400 bg-orange-500/10 border-orange-500/20";
        case "Medium":
            return "text-yellow-400 bg-yellow-500/10 border-yellow-500/20";
        default:
            return "text-blue-400 bg-blue-500/10 border-blue-500/20";
    }
}

function getSeverityIcon(severity) {
    if (severity === "Critical" || severity === "High") {
        return <ShieldAlert size={16} />;
    }

    return <AlertTriangle size={16} />;
}

export default function AIReview() {
    const [repository, setRepository] = useState("EdgeGen");
    const [fileName, setFileName] = useState("analysis.py");
    const [language, setLanguage] = useState("Python");
    const [code, setCode] = useState(SAMPLE_CODE);

    const [reviewed, setReviewed] = useState(false);
    const [loading, setLoading] = useState(false);
    const [activeTab, setActiveTab] = useState("Editor");
    const [activeFilter, setActiveFilter] = useState("All");
    const [searchQuery, setSearchQuery] = useState("");
    const [expandedFinding, setExpandedFinding] = useState(1);
    const [copiedFinding, setCopiedFinding] = useState(null);
    const [fileNameError, setFileNameError] = useState("");
    const [showHistory, setShowHistory] = useState(false);

    const detectedLanguage = useMemo(
        () => detectCodeLanguage(code),
        [code]
    );

    const hasLanguageMismatch =
        detectedLanguage !== null &&
        detectedLanguage !== language;

    const findings = INITIAL_FINDINGS;

    const filteredFindings = findings.filter((finding) => {
        const matchesFilter =
            activeFilter === "All" ||
            finding.severity === activeFilter;

        const matchesSearch =
            finding.title.toLowerCase().includes(searchQuery.toLowerCase()) ||
            finding.category.toLowerCase().includes(searchQuery.toLowerCase()) ||
            finding.description.toLowerCase().includes(searchQuery.toLowerCase());

        return matchesFilter && matchesSearch;
    });

    const handleFileNameChange = (value) => {
        setFileName(value);
        setReviewed(false);

        if (!value.trim()) {
            setFileNameError("Please enter a filename.");
            return;
        }

        const detected = detectLanguageFromFilename(value);

        if (detected) {
            setLanguage(detected);
            setFileNameError("");
        } else {
            setFileNameError(
                "Unsupported file extension. Please use .py, .js, .ts, .java, .cpp or .go."
            );
        }
    };

    const handleLanguageChange = (newLanguage) => {
        setLanguage(newLanguage);
        setFileName((previous) =>
            changeFileExtension(previous, newLanguage)
        );
        setFileNameError("");
        setReviewed(false);
    };

    const runReview = () => {
        if (!fileName.trim() || fileNameError || !code.trim()) {
            return;
        }

        if (hasLanguageMismatch) {
            return;
        }

        setLoading(true);
        setReviewed(false);

        setTimeout(() => {
            setLoading(false);
            setReviewed(true);
            setActiveTab("Results");
        }, 1200);
    };

    const copySuggestion = async (finding) => {
        try {
            await navigator.clipboard.writeText(finding.suggestedCode);
            setCopiedFinding(finding.id);

            setTimeout(() => {
                setCopiedFinding(null);
            }, 1800);
        } catch {
            alert("Unable to copy. Please copy the code manually.");
        }
    };

    const resetReview = () => {
        setReviewed(false);
        setActiveTab("Editor");
        setActiveFilter("All");
        setSearchQuery("");
    };

    const criticalCount = findings.filter(
        (item) => item.severity === "Critical"
    ).length;

    const highCount = findings.filter(
        (item) => item.severity === "High"
    ).length;

    return (
        <AppLayout>
            <div className="min-h-screen bg-[#0b0b14] text-white px-4 sm:px-6 lg:px-8 py-7">

                {/* HEADER */}
                <div className="flex flex-col lg:flex-row lg:items-center lg:justify-between gap-5 mb-8">
                    <div>
                        <div className="flex items-center gap-2 text-purple-400 text-sm font-semibold mb-2">
                            <Sparkles size={16} />
                            AI-POWERED ANALYSIS
                        </div>

                        <h1 className="text-3xl font-bold tracking-tight">
                            AI Code Review
                        </h1>

                        <p className="text-gray-400 mt-2">
                            Find bugs, security vulnerabilities and code quality issues.
                        </p>
                    </div>

                    <button
                        onClick={() => setShowHistory(!showHistory)}
                        className="flex items-center gap-2 px-4 py-2.5 rounded-xl border border-white/10 bg-white/[0.03] hover:bg-white/[0.07] transition text-sm"
                    >
                        <Clock size={16} />
                        Review History
                        {showHistory ? (
                            <ChevronUp size={16} />
                        ) : (
                            <ChevronDown size={16} />
                        )}
                    </button>
                </div>

                {/* REVIEW HISTORY */}
                {showHistory && (
                    <div className="mb-7 rounded-2xl border border-white/10 bg-[#12121e] p-5">
                        <h3 className="font-semibold mb-4">Recent Reviews</h3>

                        <div className="space-y-3">
                            {SAMPLE_HISTORY.map((item) => (
                                <div
                                    key={item.id}
                                    className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 rounded-xl bg-white/[0.03] border border-white/5 p-4"
                                >
                                    <div className="flex items-center gap-3">
                                        <FileCode2 className="text-purple-400" size={20} />

                                        <div>
                                            <p className="text-sm font-medium">
                                                {item.file}
                                            </p>
                                            <p className="text-xs text-gray-500 mt-1">
                                                {item.repository} · {item.date}
                                            </p>
                                        </div>
                                    </div>

                                    <div className="flex items-center gap-5 text-sm">
                                        <span className="text-gray-400">
                                            {item.findings} findings
                                        </span>
                                        <span className="text-purple-300 font-semibold">
                                            {item.score}/100
                                        </span>
                                    </div>
                                </div>
                            ))}
                        </div>
                    </div>
                )}

                {/* TOP STATS */}
                <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-4 mb-7">
                    <div className="rounded-2xl border border-white/10 bg-[#12121e] p-5">
                        <div className="flex justify-between items-center mb-3">
                            <span className="text-gray-400 text-sm">
                                Code Quality
                            </span>
                            <Zap size={18} className="text-purple-400" />
                        </div>
                        <p className="text-2xl font-bold">
                            {reviewed ? "72/100" : "--"}
                        </p>
                        <p className="text-xs text-gray-500 mt-1">
                            {reviewed ? "Needs improvement" : "Run a review to see score"}
                        </p>
                    </div>

                    <div className="rounded-2xl border border-white/10 bg-[#12121e] p-5">
                        <div className="flex justify-between items-center mb-3">
                            <span className="text-gray-400 text-sm">
                                Total Findings
                            </span>
                            <Bug size={18} className="text-orange-400" />
                        </div>
                        <p className="text-2xl font-bold">
                            {reviewed ? findings.length : "--"}
                        </p>
                        <p className="text-xs text-gray-500 mt-1">
                            Issues identified
                        </p>
                    </div>

                    <div className="rounded-2xl border border-white/10 bg-[#12121e] p-5">
                        <div className="flex justify-between items-center mb-3">
                            <span className="text-gray-400 text-sm">
                                Critical / High
                            </span>
                            <ShieldAlert size={18} className="text-red-400" />
                        </div>
                        <p className="text-2xl font-bold">
                            {reviewed ? criticalCount + highCount : "--"}
                        </p>
                        <p className="text-xs text-gray-500 mt-1">
                            Requires attention
                        </p>
                    </div>

                    <div className="rounded-2xl border border-white/10 bg-[#12121e] p-5">
                        <div className="flex justify-between items-center mb-3">
                            <span className="text-gray-400 text-sm">
                                Review Status
                            </span>
                            <ShieldCheck size={18} className="text-green-400" />
                        </div>
                        <p className="text-2xl font-bold">
                            {reviewed ? "Completed" : "Pending"}
                        </p>
                        <p className="text-xs text-gray-500 mt-1">
                            {reviewed ? "Demo review completed" : "Waiting for analysis"}
                        </p>
                    </div>
                </div>

                {/* PROJECT CONFIGURATION */}
                <div className="rounded-2xl border border-white/10 bg-[#12121e] p-5 mb-7">
                    <div className="flex items-center gap-2 mb-5">
                        <GitBranch size={18} className="text-purple-400" />
                        <h2 className="font-semibold">Review Configuration</h2>
                    </div>

                    <div className="grid grid-cols-1 md:grid-cols-3 gap-5">
                        <div>
                            <label className="text-xs text-gray-400 block mb-2">
                                Repository
                            </label>

                            <select
                                value={repository}
                                onChange={(e) => setRepository(e.target.value)}
                                className="w-full bg-[#1a1a29] border border-white/10 rounded-xl px-3 py-3 text-sm outline-none focus:border-purple-500"
                            >
                                <option value="EdgeGen">EdgeGen</option>
                                <option value="RepoPilot">RepoPilot</option>
                                <option value="CodeVanta">CodeVanta</option>
                            </select>
                        </div>

                        <div>
                            <label className="text-xs text-gray-400 block mb-2">
                                File Name
                            </label>

                            <input
                                value={fileName}
                                onChange={(e) =>
                                    handleFileNameChange(e.target.value)
                                }
                                placeholder="example.py"
                                className={`w-full bg-[#1a1a29] border rounded-xl px-3 py-3 text-sm outline-none focus:border-purple-500 ${fileNameError
                                    ? "border-red-500/60"
                                    : "border-white/10"
                                    }`}
                            />

                            {fileNameError && (
                                <p className="text-red-400 text-xs mt-2">
                                    {fileNameError}
                                </p>
                            )}
                        </div>

                        <div>
                            <label className="text-xs text-gray-400 block mb-2">
                                Programming Language
                            </label>

                            <select
                                value={language}
                                onChange={(e) =>
                                    handleLanguageChange(e.target.value)
                                }
                                className="w-full bg-[#1a1a29] border border-white/10 rounded-xl px-3 py-3 text-sm outline-none focus:border-purple-500"
                            >
                                {Object.keys(LANGUAGE_EXTENSIONS).map((item) => (
                                    <option key={item} value={item}>
                                        {item}
                                    </option>
                                ))}
                            </select>
                        </div>
                    </div>
                </div>

                {/* LANGUAGE MISMATCH WARNING */}
                {hasLanguageMismatch && (
                    <div className="rounded-xl border border-yellow-500/30 bg-yellow-500/[0.08] p-4 mb-6 flex items-start gap-3">
                        <AlertTriangle
                            className="text-yellow-400 shrink-0 mt-0.5"
                            size={19}
                        />

                        <div>
                            <p className="text-yellow-300 text-sm font-semibold">
                                Programming language mismatch detected
                            </p>

                            <p className="text-yellow-200/70 text-sm mt-1">
                                Your selected language is{" "}
                                <strong>{language}</strong>, but the code appears
                                to contain <strong>{detectedLanguage}</strong> syntax.
                                Please select the correct language or update your code
                                before running the review.
                            </p>
                        </div>
                    </div>
                )}

                {/* LANGUAGE DETECTION INFO */}
                {!hasLanguageMismatch && detectedLanguage && (
                    <div className="rounded-xl border border-green-500/20 bg-green-500/[0.05] p-3 mb-6 flex items-center gap-2">
                        <CheckCircle2
                            size={17}
                            className="text-green-400 shrink-0"
                        />
                        <p className="text-green-300 text-sm">
                            Code appears consistent with {language}.
                        </p>
                    </div>
                )}

                {!detectedLanguage && code.trim() && (
                    <div className="rounded-xl border border-blue-500/20 bg-blue-500/[0.05] p-3 mb-6 flex items-center gap-2">
                        <Info size={17} className="text-blue-400 shrink-0" />
                        <p className="text-blue-300 text-sm">
                            Language could not be confidently identified from the code.
                            The editor will use your selected language.
                        </p>
                    </div>
                )}

                {/* EDITOR / RESULTS */}
                <div className="rounded-2xl border border-white/10 bg-[#12121e] overflow-hidden">

                    {/* TABS */}
                    <div className="flex items-center justify-between border-b border-white/10 px-5">
                        <div className="flex gap-6">
                            {["Editor", "Results"].map((tab) => (
                                <button
                                    key={tab}
                                    onClick={() => setActiveTab(tab)}
                                    className={`py-4 text-sm font-medium border-b-2 transition ${activeTab === tab
                                        ? "text-purple-300 border-purple-500"
                                        : "text-gray-500 border-transparent hover:text-white"
                                        }`}
                                >
                                    {tab}
                                    {tab === "Results" && reviewed && (
                                        <span className="ml-2 text-xs bg-purple-500/20 text-purple-300 px-2 py-0.5 rounded-full">
                                            {findings.length}
                                        </span>
                                    )}
                                </button>
                            ))}
                        </div>

                        <span className="hidden sm:flex items-center gap-2 text-xs text-gray-500">
                            <Code2 size={14} />
                            {language}
                        </span>
                    </div>

                    {/* EDITOR TAB */}
                    {activeTab === "Editor" && (
                        <div className="p-5">
                            <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 mb-4">
                                <div className="flex items-center gap-2">
                                    <FileCode2
                                        size={18}
                                        className="text-purple-400"
                                    />
                                    <span className="text-sm font-medium">
                                        {fileName || "Untitled file"}
                                    </span>
                                </div>

                                <span className="text-xs text-gray-500">
                                    {code.split("\n").length} lines · {code.length} characters
                                </span>
                            </div>

                            <div className="relative rounded-xl border border-white/10 bg-[#090912] overflow-hidden">
                                <div className="flex">
                                    <div className="hidden sm:flex flex-col text-right px-3 py-4 text-gray-600 text-xs leading-6 border-r border-white/5 select-none">
                                        {code.split("\n").map((_, index) => (
                                            <span key={index}>
                                                {index + 1}
                                            </span>
                                        ))}
                                    </div>

                                    <textarea
                                        value={code}
                                        onChange={(e) => {
                                            setCode(e.target.value);
                                            setReviewed(false);
                                        }}
                                        spellCheck={false}
                                        className="w-full min-h-[390px] bg-transparent text-gray-200 p-4 font-mono text-sm leading-6 outline-none resize-y"
                                        placeholder="Paste your source code here..."
                                    />
                                </div>
                            </div>

                            <div className="flex flex-col sm:flex-row items-start sm:items-center justify-between gap-4 mt-5">
                                <p className="text-xs text-gray-500">
                                    Your source code is displayed in the editor.
                                </p>

                                <button
                                    onClick={runReview}
                                    disabled={
                                        loading ||
                                        !code.trim() ||
                                        !!fileNameError ||
                                        hasLanguageMismatch
                                    }
                                    className="w-full sm:w-auto flex items-center justify-center gap-2 px-6 py-3 rounded-xl bg-purple-600 hover:bg-purple-500 disabled:opacity-40 disabled:cursor-not-allowed text-white text-sm font-semibold transition"
                                >
                                    {loading ? (
                                        <>
                                            <RefreshCw
                                                size={17}
                                                className="animate-spin"
                                            />
                                            Analyzing Code...
                                        </>
                                    ) : (
                                        <>
                                            <Sparkles size={17} />
                                            Run AI Review
                                        </>
                                    )}
                                </button>
                            </div>
                        </div>
                    )}

                    {/* RESULTS TAB */}
                    {activeTab === "Results" && (
                        <div className="p-5">
                            {!reviewed ? (
                                <div className="py-16 text-center">
                                    <div className="w-16 h-16 mx-auto mb-4 rounded-2xl bg-purple-500/10 flex items-center justify-center">
                                        <Sparkles
                                            size={28}
                                            className="text-purple-400"
                                        />
                                    </div>

                                    <h3 className="text-lg font-semibold">
                                        No review results yet
                                    </h3>

                                    <p className="text-sm text-gray-500 mt-2">
                                        Run a code review to see findings and suggestions.
                                    </p>

                                    <button
                                        onClick={() => setActiveTab("Editor")}
                                        className="mt-5 px-5 py-2.5 rounded-xl bg-purple-600 hover:bg-purple-500 text-sm font-semibold"
                                    >
                                        Go to Editor
                                    </button>
                                </div>
                            ) : (
                                <>
                                    {/* SCORE */}
                                    <div className="grid grid-cols-1 md:grid-cols-3 gap-4 mb-7">
                                        <div className="md:col-span-1 rounded-xl bg-purple-500/[0.07] border border-purple-500/20 p-5">
                                            <p className="text-sm text-gray-400">
                                                Code Quality Score
                                            </p>
                                            <div className="flex items-end gap-2 mt-3">
                                                <span className="text-4xl font-bold text-purple-300">
                                                    72
                                                </span>
                                                <span className="text-gray-500 mb-1">
                                                    / 100
                                                </span>
                                            </div>
                                            <div className="w-full bg-white/10 rounded-full h-2 mt-4">
                                                <div className="bg-purple-500 h-2 rounded-full w-[72%]" />
                                            </div>
                                        </div>

                                        <div className="rounded-xl bg-white/[0.03] border border-white/10 p-5">
                                            <p className="text-sm text-gray-400">
                                                Total Issues
                                            </p>
                                            <p className="text-3xl font-bold mt-3">
                                                {findings.length}
                                            </p>
                                            <p className="text-xs text-gray-500 mt-2">
                                                Across {fileName}
                                            </p>
                                        </div>

                                        <div className="rounded-xl bg-white/[0.03] border border-white/10 p-5">
                                            <p className="text-sm text-gray-400">
                                                High Priority
                                            </p>
                                            <p className="text-3xl font-bold text-red-400 mt-3">
                                                {criticalCount + highCount}
                                            </p>
                                            <p className="text-xs text-gray-500 mt-2">
                                                Critical and high severity
                                            </p>
                                        </div>
                                    </div>

                                    {/* FINDINGS HEADER */}
                                    <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-4 mb-5">
                                        <div>
                                            <h3 className="text-lg font-semibold">
                                                Review Findings
                                            </h3>
                                            <p className="text-xs text-gray-500 mt-1">
                                                Issues identified in {fileName}
                                            </p>
                                        </div>

                                        <div className="relative">
                                            <Search
                                                size={16}
                                                className="absolute left-3 top-1/2 -translate-y-1/2 text-gray-500"
                                            />
                                            <input
                                                value={searchQuery}
                                                onChange={(e) =>
                                                    setSearchQuery(e.target.value)
                                                }
                                                placeholder="Search findings..."
                                                className="bg-[#1a1a29] border border-white/10 rounded-xl pl-9 pr-3 py-2.5 text-sm outline-none focus:border-purple-500 w-full lg:w-64"
                                            />
                                        </div>
                                    </div>

                                    {/* FILTERS */}
                                    <div className="flex flex-wrap items-center gap-2 mb-5">
                                        <Filter
                                            size={15}
                                            className="text-gray-500 mr-1"
                                        />

                                        {["All", "Critical", "High", "Medium"].map(
                                            (filter) => (
                                                <button
                                                    key={filter}
                                                    onClick={() =>
                                                        setActiveFilter(filter)
                                                    }
                                                    className={`px-3 py-1.5 rounded-lg text-xs font-medium transition ${activeFilter === filter
                                                        ? "bg-purple-500/20 text-purple-300 border border-purple-500/30"
                                                        : "bg-white/[0.03] text-gray-400 border border-white/10 hover:text-white"
                                                        }`}
                                                >
                                                    {filter}
                                                </button>
                                            )
                                        )}
                                    </div>

                                    {/* FINDINGS LIST */}
                                    <div className="space-y-3">
                                        {filteredFindings.length === 0 ? (
                                            <div className="text-center py-10 text-gray-500 text-sm">
                                                No findings match your search.
                                            </div>
                                        ) : (
                                            filteredFindings.map((finding) => {
                                                const isExpanded =
                                                    expandedFinding === finding.id;

                                                return (
                                                    <div
                                                        key={finding.id}
                                                        className="rounded-xl border border-white/10 bg-white/[0.02] overflow-hidden"
                                                    >
                                                        <button
                                                            onClick={() =>
                                                                setExpandedFinding(
                                                                    isExpanded
                                                                        ? null
                                                                        : finding.id
                                                                )
                                                            }
                                                            className="w-full flex items-center justify-between gap-4 p-4 text-left hover:bg-white/[0.03] transition"
                                                        >
                                                            <div className="flex items-start gap-3 min-w-0">
                                                                <div className="mt-1 text-orange-400">
                                                                    {getSeverityIcon(
                                                                        finding.severity
                                                                    )}
                                                                </div>

                                                                <div className="min-w-0">
                                                                    <p className="text-sm font-semibold">
                                                                        {finding.title}
                                                                    </p>

                                                                    <div className="flex flex-wrap gap-2 mt-2">
                                                                        <span
                                                                            className={`px-2 py-1 rounded-md border text-[10px] font-semibold ${getSeverityColor(
                                                                                finding.severity
                                                                            )}`}
                                                                        >
                                                                            {finding.severity}
                                                                        </span>

                                                                        <span className="px-2 py-1 rounded-md bg-white/5 text-gray-400 text-[10px]">
                                                                            {finding.category}
                                                                        </span>

                                                                        <span className="px-2 py-1 rounded-md bg-white/5 text-gray-400 text-[10px]">
                                                                            Line {finding.line}
                                                                        </span>
                                                                    </div>
                                                                </div>
                                                            </div>

                                                            {isExpanded ? (
                                                                <ChevronUp
                                                                    size={18}
                                                                    className="text-gray-500 shrink-0"
                                                                />
                                                            ) : (
                                                                <ChevronDown
                                                                    size={18}
                                                                    className="text-gray-500 shrink-0"
                                                                />
                                                            )}
                                                        </button>

                                                        {isExpanded && (
                                                            <div className="px-4 pb-5 border-t border-white/5">
                                                                <div className="pt-4">
                                                                    <p className="text-xs font-semibold text-gray-400 mb-2">
                                                                        DESCRIPTION
                                                                    </p>
                                                                    <p className="text-sm text-gray-300 leading-relaxed">
                                                                        {finding.description}
                                                                    </p>
                                                                </div>

                                                                <div className="mt-5">
                                                                    <p className="text-xs font-semibold text-purple-300 mb-2">
                                                                        SUGGESTED FIX
                                                                    </p>
                                                                    <p className="text-sm text-gray-400 mb-3">
                                                                        {finding.suggestion}
                                                                    </p>

                                                                    <div className="relative rounded-xl bg-[#090912] border border-white/10 overflow-hidden">
                                                                        <div className="flex items-center justify-between px-4 py-2 border-b border-white/5">
                                                                            <span className="text-xs text-gray-500">
                                                                                Suggested code
                                                                            </span>

                                                                            <button
                                                                                onClick={() =>
                                                                                    copySuggestion(
                                                                                        finding
                                                                                    )
                                                                                }
                                                                                className="flex items-center gap-1.5 text-xs text-purple-300 hover:text-purple-200"
                                                                            >
                                                                                {copiedFinding ===
                                                                                    finding.id ? (
                                                                                    <>
                                                                                        <Check
                                                                                            size={14}
                                                                                        />
                                                                                        Copied
                                                                                    </>
                                                                                ) : (
                                                                                    <>
                                                                                        <Copy
                                                                                            size={14}
                                                                                        />
                                                                                        Copy
                                                                                    </>
                                                                                )}
                                                                            </button>
                                                                        </div>

                                                                        <pre className="p-4 text-xs sm:text-sm text-green-300 overflow-x-auto leading-6">
                                                                            <code>
                                                                                {finding.suggestedCode}
                                                                            </code>
                                                                        </pre>
                                                                    </div>
                                                                </div>
                                                            </div>
                                                        )}
                                                    </div>
                                                );
                                            })
                                        )}
                                    </div>

                                    {/* REVIEW SUMMARY */}
                                    <div className="mt-7 rounded-xl border border-purple-500/20 bg-purple-500/[0.06] p-5">
                                        <div className="flex items-center gap-2 mb-3">
                                            <Sparkles
                                                size={18}
                                                className="text-purple-400"
                                            />
                                            <h3 className="font-semibold text-sm">
                                                Review Summary
                                            </h3>
                                        </div>

                                        <p className="text-sm text-gray-300 leading-relaxed">
                                            The review identified {findings.length} issues
                                            in your code, including a potential division
                                            by zero, a possible SQL injection
                                            vulnerability, and missing input validation.
                                            Address the critical and high-priority
                                            findings first to improve reliability and
                                            security.
                                        </p>
                                    </div>

                                    <div className="flex justify-end mt-6">
                                        <button
                                            onClick={resetReview}
                                            className="flex items-center gap-2 px-5 py-2.5 rounded-xl border border-white/10 bg-white/[0.03] hover:bg-white/[0.07] text-sm transition"
                                        >
                                            <RefreshCw size={15} />
                                            Review Again
                                        </button>
                                    </div>
                                </>
                            )}
                        </div>
                    )}
                </div>

                {/* DEMO NOTICE */}
                <div className="flex items-start gap-3 mt-6 p-4 rounded-xl border border-blue-500/20 bg-blue-500/[0.05]">
                    <Info
                        size={18}
                        className="text-blue-400 shrink-0 mt-0.5"
                    />

                    <div>
                        <p className="text-sm font-semibold text-blue-300">
                            Frontend demonstration mode
                        </p>
                        <p className="text-xs text-gray-400 mt-1 leading-relaxed">
                            Language mismatch detection uses basic frontend syntax
                            patterns. Review findings and quality scores are currently
                            sample data. Actual AI analysis and reliable programming
                            language validation will be handled through the backend
                            integration.
                        </p>
                    </div>
                </div>
            </div>
        </AppLayout>
    );
}
