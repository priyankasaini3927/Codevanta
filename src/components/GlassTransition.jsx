
import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";

const SHARDS = [
    { points: "0,0 180,0 240,120 130,190 0,130", x: -180, y: -130, r: -24 },
    { points: "180,0 390,0 360,150 240,120", x: -90, y: -180, r: 18 },
    { points: "390,0 620,0 560,130 360,150", x: 80, y: -190, r: 22 },
    { points: "620,0 820,0 760,150 560,130", x: 180, y: -150, r: 30 },
    { points: "820,0 1000,0 1000,170 860,190 760,150", x: 220, y: -100, r: 20 },
    { points: "0,130 130,190 210,330 90,390 0,320", x: -210, y: -40, r: -30 },
    { points: "130,190 240,120 360,150 390,280 210,330", x: -120, y: -70, r: -18 },
    { points: "360,150 560,130 620,270 480,350 390,280", x: 40, y: -120, r: 24 },
    { points: "560,130 760,150 820,300 620,270", x: 130, y: -70, r: 18 },
    { points: "760,150 860,190 1000,170 1000,350 820,300", x: 220, y: 20, r: 28 },
    { points: "0,320 90,390 210,330 260,520 140,700 0,700", x: -190, y: 120, r: -22 },
    { points: "210,330 390,280 480,350 430,510 260,520", x: -100, y: 100, r: -20 },
    { points: "480,350 620,270 820,300 760,500 590,540 430,510", x: 80, y: 100, r: 22 },
    { points: "820,300 1000,350 1000,700 850,700 760,500", x: 190, y: 120, r: 25 },
    { points: "140,700 260,520 430,510 470,700", x: -100, y: 190, r: -18 },
    { points: "430,510 590,540 760,500 850,700 470,700", x: 80, y: 190, r: 18 },
];

const CRACKS = [
    "M500 350 L500 0",
    "M500 350 L1000 350",
    "M500 350 L500 700",
    "M500 350 L0 350",
    "M500 350 L220 0",
    "M500 350 L820 0",
    "M500 350 L180 700",
    "M500 350 L850 700",
    "M500 350 L340 170 L270 120",
    "M500 350 L650 180 L730 110",
    "M500 350 L350 470 L280 570",
    "M500 350 L680 470 L760 590",
    "M500 350 L440 250 L390 220",
    "M500 350 L570 250 L630 210",
    "M500 350 L430 440 L370 490",
    "M500 350 L590 440 L650 500",
    "M220 0 L270 120 L180 190 L130 190",
    "M820 0 L730 110 L760 150 L860 190",
    "M180 700 L280 570 L260 520 L140 700",
    "M850 700 L760 590 L760 500 L850 700",
];

function GlassTransition() {
    const navigate = useNavigate();

    const [active, setActive] = useState(false);

    const navigateRef = useRef(navigate);
    const activeRef = useRef(false);
    const timersRef = useRef([]);
    useEffect(() => {
        navigateRef.current = navigate;
    }, [navigate]);

    // Keep the latest navigation function without restarting the listener.


    useEffect(() => {
        const handleTransition = (event) => {
            const target = event.detail?.to;

            if (!target || activeRef.current) return;

            activeRef.current = true;
            setActive(true);

            // Change page after the cracks have spread.
            const navigationTimer = setTimeout(() => {
                navigateRef.current(target);
            }, 450);

            // Remove the complete glass effect.
            const finishTimer = setTimeout(() => {
                setActive(false);
                activeRef.current = false;
                timersRef.current = [];
            }, 500);

            timersRef.current = [navigationTimer, finishTimer];
        };

        window.addEventListener("glass-transition", handleTransition);

        return () => {
            window.removeEventListener("glass-transition", handleTransition);

            timersRef.current.forEach((timer) => clearTimeout(timer));
            timersRef.current = [];
        };
    }, []);

    if (!active) return null;

    return (
        <div className="glass-transition-overlay">
            <div className="glass-impact-flash" />

            <svg
                className="glass-crack-lines"
                viewBox="0 0 1000 700"
                preserveAspectRatio="none"
            >
                <defs>
                    <filter id="crack-glow">
                        <feGaussianBlur stdDeviation="2" result="blur" />
                        <feMerge>
                            <feMergeNode in="blur" />
                            <feMergeNode in="SourceGraphic" />
                        </feMerge>
                    </filter>
                </defs>

                <g className="glass-cracks" filter="url(#crack-glow)">
                    {CRACKS.map((path, index) => (
                        <path key={index} d={path} />
                    ))}
                </g>
            </svg>

            <svg
                className="glass-shards-layer"
                viewBox="0 0 1000 700"
                preserveAspectRatio="none"
            >
                <defs>
                    <linearGradient id="glass-gradient" x1="0" y1="0" x2="1" y2="1">
                        <stop offset="0%" stopColor="#c4b5fd" stopOpacity="0.30" />
                        <stop offset="50%" stopColor="#6366f1" stopOpacity="0.12" />
                        <stop offset="100%" stopColor="#22d3ee" stopOpacity="0.25" />
                    </linearGradient>
                </defs>

                {SHARDS.map((shard, index) => (
                    <polygon
                        key={index}
                        className="glass-shard"
                        points={shard.points}
                        style={{
                            "--shard-x": `${shard.x}px`,
                            "--shard-y": `${shard.y}px`,
                            "--shard-r": `${shard.r}deg`,
                            "--shard-delay": `${300 + (index % 4) * 30}ms`,
                        }}
                        fill="url(#glass-gradient)"
                    />
                ))}
            </svg>
        </div>
    );
}

export default GlassTransition;
