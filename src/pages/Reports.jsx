
import {
    Sparkles,
    TrendingUp,
    TrendingDown,
    ShieldCheck,
    Bug,
    Activity,
    Code2,
    AlertTriangle,
    Download,
} from "lucide-react";
import AppLayout from "../components/AppLayout";

import {
    ResponsiveContainer,
    AreaChart,
    Area,
    CartesianGrid,
    XAxis,
    YAxis,
    Tooltip,
    BarChart,
    Bar,
    PieChart,
    Pie,
    Cell,
} from "recharts";

const qualityData = [
    { month: "Jul", score: 62 },
    { month: "Aug", score: 68 },
    { month: "Sep", score: 65 },
    { month: "Oct", score: 74 },
    { month: "Nov", score: 81 },
    { month: "Dec", score: 92 },
];

const issuesData = [
    { month: "Jul", bugs: 18, fixed: 10 },
    { month: "Aug", bugs: 24, fixed: 16 },
    { month: "Sep", bugs: 20, fixed: 15 },
    { month: "Oct", bugs: 16, fixed: 13 },
    { month: "Nov", bugs: 12, fixed: 10 },
    { month: "Dec", bugs: 8, fixed: 7 },
];

const repositoryData = [
    { name: "EdgeGen", score: 94 },
    { name: "Sarvya", score: 88 },
    { name: "GenOps", score: 82 },
    { name: "Email Classifier", score: 91 },
];

const securityData = [
    { name: "Critical", value: 2, color: "#EF4444" },
    { name: "High", value: 5, color: "#F97316" },
    { name: "Medium", value: 8, color: "#EAB308" },
    { name: "Low", value: 12, color: "#3B82F6" },
];

const stats = [
    {
        label: "Overall Code Quality",
        value: "92%",
        change: "+8.4%",
        description: "Compared to last month",
        icon: ShieldCheck,
        color: "text-purple-400",
        bg: "bg-purple-500/10",
        trend: "up",
    },
    {
        label: "Issues Detected",
        value: "27",
        change: "-12%",
        description: "Compared to last month",
        icon: Bug,
        color: "text-orange-400",
        bg: "bg-orange-500/10",
        trend: "down",
    },
    {
        label: "Security Score",
        value: "96%",
        change: "+5.2%",
        description: "Compared to last month",
        icon: ShieldCheck,
        color: "text-emerald-400",
        bg: "bg-emerald-500/10",
        trend: "up",
    },
    {
        label: "Repositories Analyzed",
        value: "12",
        change: "+2",
        description: "Compared to last month",
        icon: Code2,
        color: "text-blue-400",
        bg: "bg-blue-500/10",
        trend: "up",
    },
];

const tooltipStyle = {
    backgroundColor: "#17172F",
    border: "1px solid rgba(168, 85, 247, 0.25)",
    borderRadius: "12px",
    color: "#fff",
};

function Reports() {
    return (
        <AppLayout>
            <div className="w-full text-white">
                <div className="max-w-[1500px] mx-auto">

                    {/* Header */}
                    <div className="flex flex-col md:flex-row md:items-center md:justify-between gap-5 mb-9">
                        <div>
                            <div className="flex items-center gap-2 text-purple-400 text-sm mb-2">
                                <Sparkles size={15} />
                                Repository Intelligence
                            </div>

                            <h1 className="text-3xl md:text-4xl font-bold">
                                Reports & Analytics
                            </h1>

                            <p className="text-gray-400 mt-2">
                                Understand code quality, security and repository performance.
                            </p>
                        </div>

                        <button
                            onClick={() => window.print()}
                            className="flex items-center justify-center gap-2 px-5 py-3 rounded-xl bg-gradient-to-r from-purple-600 to-blue-600 hover:from-purple-500 hover:to-blue-500 text-white text-sm font-semibold shadow-lg shadow-purple-900/30 transition"
                        >
                            <Download size={17} />
                            Export Report
                        </button>
                    </div>

                    {/* Stats */}
                    <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-5 mb-8">
                        {stats.map((stat) => {
                            const Icon = stat.icon;
                            const TrendIcon =
                                stat.trend === "up" ? TrendingUp : TrendingDown;

                            return (
                                <div
                                    key={stat.label}
                                    className="bg-[#111126] border border-purple-500/15 rounded-2xl p-5 hover:border-purple-500/35 transition"
                                >
                                    <div className="flex items-center justify-between mb-5">
                                        <span className="text-gray-400 text-sm">
                                            {stat.label}
                                        </span>

                                        <div className={`p-2.5 rounded-xl ${stat.bg}`}>
                                            <Icon size={19} className={stat.color} />
                                        </div>
                                    </div>

                                    <h2 className="text-3xl font-bold mb-3">
                                        {stat.value}
                                    </h2>

                                    <div className="flex items-center gap-2">
                                        <span className="flex items-center gap-1 text-xs text-emerald-400">
                                            <TrendIcon size={13} />
                                            {stat.change}
                                        </span>

                                        <span className="text-xs text-gray-500">
                                            {stat.description}
                                        </span>
                                    </div>
                                </div>
                            );
                        })}
                    </div>

                    {/* Quality Trend and Security */}
                    <div className="grid grid-cols-1 xl:grid-cols-3 gap-6 mb-6">

                        {/* Quality chart */}
                        <div className="xl:col-span-2 bg-[#111126] border border-purple-500/15 rounded-2xl p-5 md:p-6">
                            <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 mb-6">
                                <div>
                                    <h2 className="text-lg font-semibold">
                                        Code Quality Trend
                                    </h2>
                                    <p className="text-sm text-gray-500 mt-1">
                                        Overall quality score over the last 6 months
                                    </p>
                                </div>

                                <span className="text-xs text-purple-300 bg-purple-500/10 px-3 py-2 rounded-lg">
                                    Last 6 months
                                </span>
                            </div>

                            <div className="h-[280px] w-full">
                                <ResponsiveContainer width="100%" height="100%">
                                    <AreaChart data={qualityData}>
                                        <defs>
                                            <linearGradient id="qualityGradient" x1="0" y1="0" x2="0" y2="1">
                                                <stop offset="0%" stopColor="#A855F7" stopOpacity={0.4} />
                                                <stop offset="95%" stopColor="#A855F7" stopOpacity={0} />
                                            </linearGradient>
                                        </defs>

                                        <CartesianGrid stroke="#292943" strokeDasharray="4 4" vertical={false} />

                                        <XAxis
                                            dataKey="month"
                                            stroke="#77778F"
                                            tickLine={false}
                                            axisLine={false}
                                        />

                                        <YAxis
                                            domain={[0, 100]}
                                            stroke="#77778F"
                                            tickLine={false}
                                            axisLine={false}
                                        />

                                        <Tooltip contentStyle={tooltipStyle} />

                                        <Area
                                            type="monotone"
                                            dataKey="score"
                                            name="Quality Score"
                                            stroke="#A855F7"
                                            strokeWidth={3}
                                            fill="url(#qualityGradient)"
                                        />
                                    </AreaChart>
                                </ResponsiveContainer>
                            </div>
                        </div>

                        {/* Security breakdown */}
                        <div className="bg-[#111126] border border-purple-500/15 rounded-2xl p-5 md:p-6">
                            <h2 className="text-lg font-semibold">
                                Security Findings
                            </h2>

                            <p className="text-sm text-gray-500 mt-1">
                                Vulnerabilities by severity
                            </p>

                            <div className="h-[210px] relative mt-3">
                                <ResponsiveContainer width="100%" height="100%">
                                    <PieChart>
                                        <Pie
                                            data={securityData}
                                            dataKey="value"
                                            nameKey="name"
                                            innerRadius={58}
                                            outerRadius={85}
                                            paddingAngle={4}
                                            stroke="none"
                                        >
                                            {securityData.map((entry) => (
                                                <Cell
                                                    key={entry.name}
                                                    fill={entry.color}
                                                />
                                            ))}
                                        </Pie>

                                        <Tooltip contentStyle={tooltipStyle} />
                                    </PieChart>
                                </ResponsiveContainer>

                                <div className="absolute inset-0 flex flex-col items-center justify-center pointer-events-none">
                                    <span className="text-3xl font-bold">27</span>
                                    <span className="text-xs text-gray-500">Findings</span>
                                </div>
                            </div>

                            <div className="space-y-3 mt-2">
                                {securityData.map((item) => (
                                    <div key={item.name} className="flex items-center justify-between">
                                        <div className="flex items-center gap-2">
                                            <span
                                                className="w-2.5 h-2.5 rounded-full"
                                                style={{ backgroundColor: item.color }}
                                            />
                                            <span className="text-sm text-gray-400">
                                                {item.name}
                                            </span>
                                        </div>

                                        <span className="text-sm font-semibold">
                                            {item.value}
                                        </span>
                                    </div>
                                ))}
                            </div>
                        </div>
                    </div>

                    {/* Issue trends */}
                    <div className="bg-[#111126] border border-purple-500/15 rounded-2xl p-5 md:p-6 mb-6">
                        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 mb-6">
                            <div>
                                <h2 className="text-lg font-semibold">
                                    Issue Detection & Resolution
                                </h2>
                                <p className="text-sm text-gray-500 mt-1">
                                    Compare detected bugs with resolved issues
                                </p>
                            </div>

                            <div className="flex items-center gap-4 text-xs">
                                <span className="flex items-center gap-2 text-gray-400">
                                    <span className="w-2.5 h-2.5 rounded-full bg-purple-500" />
                                    Detected
                                </span>

                                <span className="flex items-center gap-2 text-gray-400">
                                    <span className="w-2.5 h-2.5 rounded-full bg-blue-400" />
                                    Fixed
                                </span>
                            </div>
                        </div>

                        <div className="h-[290px] w-full">
                            <ResponsiveContainer width="100%" height="100%">
                                <BarChart data={issuesData} barGap={8}>
                                    <CartesianGrid stroke="#292943" strokeDasharray="4 4" vertical={false} />

                                    <XAxis
                                        dataKey="month"
                                        stroke="#77778F"
                                        tickLine={false}
                                        axisLine={false}
                                    />

                                    <YAxis
                                        stroke="#77778F"
                                        tickLine={false}
                                        axisLine={false}
                                    />

                                    <Tooltip contentStyle={tooltipStyle} />

                                    <Bar
                                        dataKey="bugs"
                                        name="Detected"
                                        fill="#A855F7"
                                        radius={[5, 5, 0, 0]}
                                    />

                                    <Bar
                                        dataKey="fixed"
                                        name="Fixed"
                                        fill="#60A5FA"
                                        radius={[5, 5, 0, 0]}
                                    />
                                </BarChart>
                            </ResponsiveContainer>
                        </div>
                    </div>

                    {/* Repository performance */}
                    <div className="bg-[#111126] border border-purple-500/15 rounded-2xl p-5 md:p-6 mb-6">
                        <div className="mb-6">
                            <h2 className="text-lg font-semibold">
                                Repository Performance
                            </h2>
                            <p className="text-sm text-gray-500 mt-1">
                                Code quality score across connected repositories
                            </p>
                        </div>

                        <div className="h-[260px] w-full">
                            <ResponsiveContainer width="100%" height="100%">
                                <BarChart
                                    data={repositoryData}
                                    layout="vertical"
                                    margin={{ left: 10, right: 25 }}
                                >
                                    <CartesianGrid stroke="#292943" strokeDasharray="4 4" horizontal={false} />

                                    <XAxis
                                        type="number"
                                        domain={[0, 100]}
                                        stroke="#77778F"
                                        tickLine={false}
                                        axisLine={false}
                                    />

                                    <YAxis
                                        type="category"
                                        dataKey="name"
                                        stroke="#B0B0C5"
                                        tickLine={false}
                                        axisLine={false}
                                        width={115}
                                    />

                                    <Tooltip contentStyle={tooltipStyle} />

                                    <Bar
                                        dataKey="score"
                                        name="Quality Score"
                                        fill="#9333EA"
                                        radius={[0, 7, 7, 0]}
                                        barSize={22}
                                    />
                                </BarChart>
                            </ResponsiveContainer>
                        </div>
                    </div>

                    {/* AI insights */}
                    <div className="bg-gradient-to-r from-purple-900/30 to-blue-900/20 border border-purple-500/20 rounded-2xl p-6 mb-6">
                        <div className="flex items-center gap-3 mb-4">
                            <div className="p-2.5 rounded-xl bg-purple-500/15">
                                <Sparkles size={21} className="text-purple-300" />
                            </div>

                            <div>
                                <h2 className="text-lg font-semibold">
                                    AI-Generated Insights
                                </h2>
                                <p className="text-xs text-purple-300 mt-1">
                                    Repository analysis summary
                                </p>
                            </div>
                        </div>

                        <div className="grid grid-cols-1 md:grid-cols-3 gap-5">
                            <div className="flex gap-3">
                                <ShieldCheck size={20} className="text-emerald-400 shrink-0 mt-1" />
                                <div>
                                    <h3 className="text-sm font-semibold">Quality Improving</h3>
                                    <p className="text-xs text-gray-400 mt-1 leading-relaxed">
                                        Overall code quality has increased in the sample reporting period.
                                    </p>
                                </div>
                            </div>

                            <div className="flex gap-3">
                                <AlertTriangle size={20} className="text-orange-400 shrink-0 mt-1" />
                                <div>
                                    <h3 className="text-sm font-semibold">Security Attention</h3>
                                    <p className="text-xs text-gray-400 mt-1 leading-relaxed">
                                        Critical and high-severity findings should be prioritized.
                                    </p>
                                </div>
                            </div>

                            <div className="flex gap-3">
                                <Activity size={20} className="text-blue-400 shrink-0 mt-1" />
                                <div>
                                    <h3 className="text-sm font-semibold">Issue Resolution</h3>
                                    <p className="text-xs text-gray-400 mt-1 leading-relaxed">
                                        The sample data shows fewer detected issues in recent months.
                                    </p>
                                </div>
                            </div>
                        </div>
                    </div>

                    <div className="flex items-center gap-2 text-xs text-gray-500">
                        <Sparkles size={14} className="text-purple-400" />
                        All analytics currently use demonstration data. Live GitHub and AI analytics will be integrated later.
                    </div>

                </div>
            </div>
        </AppLayout>
    );
}

export default Reports;
