
import React from "react";
import {
    ArrowRight,
    Play,
    Bug,
    Sparkles,
    Wrench,
    BarChart3,
} from "lucide-react";

function GithubLogo({ size = 28, className = "" }) {
    return (
        <svg
            width={size}
            height={size}
            viewBox="0 0 24 24"
            fill="currentColor"
            className={className}
            aria-label="GitHub"
        >
            <path d="M12 .9a11.1 11.1 0 0 0-3.51 21.63c.55.1.76-.24.76-.54v-2.1c-3.1.68-3.76-1.32-3.76-1.32-.5-1.3-1.24-1.65-1.24-1.65-1.02-.7.08-.69.08-.69 1.13.08 1.72 1.16 1.72 1.16 1 .1.75 2.06 3.25 1.56.1-.73.4-1.22.7-1.5-2.48-.28-5.08-1.24-5.08-5.52 0-1.22.44-2.21 1.16-2.99-.12-.29-.5-1.42.11-2.95 0 0 .95-.3 3.05 1.14a10.6 10.6 0 0 1 5.55 0c2.1-1.44 3.04-1.14 3.04-1.14.61 1.53.23 2.66.12 2.95.72.78 1.15 1.77 1.15 2.99 0 4.29-2.6 5.24-5.09 5.52.4.35.75 1.03.75 2.08v3.08c0 .3.2.65.76.54A11.1 11.1 0 0 0 12 .9Z" />
        </svg>
    );
}

function LaptopIllustration() {
    /* ------------------------------------------------------------------
       Tiny 3D engine: the laptop is modelled in real 3D (x = right,
       y = up, z = towards the user) and projected with yaw, pitch and
       camera perspective. Tweak YAW / PITCH / CAM to change the angle.
    ------------------------------------------------------------------ */
    const YAW = (28 * Math.PI) / 180; // laptop turned to face slightly right
    const PITCH = (22 * Math.PI) / 180; // camera looks down onto the deck
    const CAM = 1000; // camera distance (perspective strength)
    const SCALE = 1.32;
    const OX = 330;
    const OY = 366;

    const cy = Math.cos(YAW);
    const sy = Math.sin(YAW);
    const cp = Math.cos(PITCH);
    const sp = Math.sin(PITCH);

    const P = ([x, y, z]) => {
        const X = x * cy + z * sy;
        const Z0 = -x * sy + z * cy;
        const Y = y * cp - Z0 * sp;
        const Z = y * sp + Z0 * cp;
        const k = (CAM / (CAM - Z)) * SCALE;
        return [OX + X * k, OY - Y * k];
    };

    const f = (n) => n.toFixed(1);
    const f4 = (n) => n.toFixed(4);
    const path = (pts) => `M${pts.map((p) => `${f(p[0])} ${f(p[1])}`).join("L")}Z`;
    const add = (a, b) => [a[0] + b[0], a[1] + b[1], a[2] + b[2]];
    const sub = (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
    const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
    const cross = (a, b) => [
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    ];
    const mix = (lo, hi, t) =>
        lo.map((v, i) => Math.round(v + (hi[i] - v) * Math.min(1, Math.max(0, t)))).join(",");

    // Direction towards the camera, expressed in laptop space
    const VIEW = [-cp * sy, sp, cp * cy];
    // Soft light from the upper-left-front
    const LIGHT = [-0.35, 0.6, 0.72];

    const roundRect = (x0, y0, x1, y1, r, n = 6) => {
        const pts = [];
        const arc = (cx, cz, a0) => {
            for (let i = 0; i <= n; i++) {
                const a = a0 + (i / n) * (Math.PI / 2);
                pts.push([cx + r * Math.cos(a), cz + r * Math.sin(a)]);
            }
        };
        arc(x1 - r, y0 + r, -Math.PI / 2);
        arc(x1 - r, y1 - r, 0);
        arc(x0 + r, y1 - r, Math.PI / 2);
        arc(x0 + r, y0 + r, Math.PI);
        return pts;
    };

    // Side walls of an extruded outline: only the camera-facing ones are kept
    const sideFaces = (ring, lift) =>
        ring
            .map((a, i) => {
                const b = ring[(i + 1) % ring.length];
                const n = cross(sub(b, a), lift);
                const len = Math.hypot(n[0], n[1], n[2]);
                if (!len) return null;
                const nn = [n[0] / len, n[1] / len, n[2] / len];
                if (dot(nn, VIEW) <= 0.02) return null;
                const fill = `rgb(${mix([66, 48, 112], [232, 220, 254], 0.25 + 0.75 * Math.max(0, dot(nn, LIGHT)))})`;
                return {
                    d: path([P(a), P(b), P(add(b, lift)), P(add(a, lift))]),
                    fill,
                };
            })
            .filter(Boolean);

    /* ---------------- Base (keyboard deck) ---------------- */
    const W = 300;
    const D = 210;
    const T = 11;
    const baseRing = roundRect(-W / 2, -D / 2, W / 2, D / 2, 15, 10).map(([a, b]) => [a, 0, -b]);
    const baseSides = sideFaces(baseRing, [0, T, 0]);
    const baseTop = baseRing.map(([x, , z]) => P([x, T, z]));

    const shadowPts = roundRect(-172, -128, 172, 128, 36, 8).map(([a, b]) => P([a + 16, 0, b - 4]));
    const glowPts = roundRect(-150, -100, 150, 100, 30).map(([a, b]) => P([a, 0, b]));

    const wellPts = roundRect(-133, -82, 133, 14, 5).map(([a, b]) => P([a, T, b]));
    const padPts = roundRect(-50, 42, 50, 92, 7).map(([a, b]) => P([a, T, b]));

    // Keyboard: every row is stretched to span the full width
    const KEY_H = 2.4;
    const KEY_I = 0.9;
    const GAP = 3;
    const KW = 258;
    const rows = [
        { z: -78, d: 8, w: Array(14).fill(1) },
        { z: -67, d: 13, w: [...Array(13).fill(1), 1.8] },
        { z: -51, d: 13, w: [1.5, ...Array(12).fill(1), 1.5] },
        { z: -35, d: 13, w: [1.8, ...Array(11).fill(1), 2.2] },
        { z: -19, d: 13, w: [2.3, ...Array(10).fill(1), 2.7] },
        { z: -3, d: 13, w: [1.3, 1, 1.3, 6, 1.3, 1, 1, 1] },
    ];
    const keys = [];
    rows.forEach((row) => {
        const sum = row.w.reduce((s, v) => s + v, 0);
        const unit = (KW - GAP * (row.w.length - 1)) / sum;
        let x = -KW / 2;
        const rowKeys = [];
        row.w.forEach((w) => {
            rowKeys.push({ x0: x, x1: x + w * unit, z0: row.z, z1: row.z + row.d });
            x += w * unit + GAP;
        });
        // paint far keys first (right to left) so nearer keys overlap correctly
        keys.push(...rowKeys.reverse());
    });

    // Side ports on the visible left wall
    const port = (z0, z1) =>
        path([
            P([-W / 2, 3.2, z0]),
            P([-W / 2, 3.2, z1]),
            P([-W / 2, 7.4, z1]),
            P([-W / 2, 7.4, z0]),
        ]);

    // Hinge bar in front of the lid
    const HX = 122;
    const hingeTop = path([
        P([-HX, T + 6, -103]),
        P([HX, T + 6, -103]),
        P([HX, T + 6, -90]),
        P([-HX, T + 6, -90]),
    ]);
    const hingeFront = path([
        P([-HX, T, -90]),
        P([HX, T, -90]),
        P([HX, T + 6, -90]),
        P([-HX, T + 6, -90]),
    ]);
    const hingeLeft = path([
        P([-HX, T, -103]),
        P([-HX, T, -90]),
        P([-HX, T + 6, -90]),
        P([-HX, T + 6, -103]),
    ]);

    /* ---------------- Lid (screen) ---------------- */
    const AL = (14 * Math.PI) / 180; // lid leans back from vertical
    const SW = 300;
    const SH = 198;
    const ST = 7;
    const ZH = -98;
    const S = (u, v, o = 0) => [
        u,
        T + v * Math.cos(AL) + o * Math.sin(AL),
        ZH - v * Math.sin(AL) + o * Math.cos(AL),
    ];
    const slabUV = roundRect(-SW / 2, 0, SW / 2, SH, 9);
    const slabRing = slabUV.map(([u, v]) => S(u, v, 0));
    const slabLift = [0, ST * Math.sin(AL), ST * Math.cos(AL)];
    const slabSides = sideFaces(slabRing, slabLift);
    const bezelPts = slabUV.map(([u, v]) => P(S(u, v, ST)));
    const dispPts = roundRect(-141, 17, 141, SH - 10, 5).map(([u, v]) => P(S(u, v, ST + 0.3)));
    const onScreen = (u, v) => P(S(u, v, ST + 0.4));
    const screenMatrix = (u0, v0) => {
        const p0 = onScreen(u0, v0);
        const px = onScreen(u0 + 1, v0);
        const py = onScreen(u0, v0 - 1);
        return `matrix(${f4(px[0] - p0[0])} ${f4(px[1] - p0[1])} ${f4(py[0] - p0[0])} ${f4(py[1] - p0[1])} ${f(p0[0])} ${f(p0[1])})`;
    };
    const sheen = (pts) => path(pts.map(([u, v]) => onScreen(u, v)));
    const cam = onScreen(0, SH - 4.5);

    return (
        <div className="relative mx-auto flex min-h-[420px] w-full max-w-[680px] items-center justify-center overflow-visible sm:min-h-[500px]">

            {/* Purple and blue atmosphere */}
            <div className="absolute left-[5%] top-[18%] h-[300px] w-[300px] rounded-full bg-purple-700/40 blur-[100px]" />
            <div className="absolute left-[32%] top-[18%] h-[270px] w-[270px] rounded-full bg-fuchsia-600/35 blur-[100px]" />
            <div className="absolute right-[2%] top-[35%] h-[240px] w-[240px] rounded-full bg-blue-600/25 blur-[100px]" />

            {/* Orbital curves */}
            <svg
                className="pointer-events-none absolute inset-0 z-0 h-full w-full overflow-visible"
                viewBox="0 0 680 500"
                fill="none"
                aria-hidden="true"
            >
                <defs>
                    <linearGradient id="laptopOrbitOne" x1="0" y1="0" x2="680" y2="500">
                        <stop stopColor="#7C3AED" stopOpacity="0" />
                        <stop offset=".3" stopColor="#A855F7" />
                        <stop offset=".55" stopColor="#E879F9" />
                        <stop offset=".8" stopColor="#818CF8" />
                        <stop offset="1" stopColor="#2563EB" stopOpacity="0" />
                    </linearGradient>
                    <filter id="laptopOrbitGlow">
                        <feGaussianBlur stdDeviation="4" result="blur" />
                        <feMerge>
                            <feMergeNode in="blur" />
                            <feMergeNode in="SourceGraphic" />
                        </feMerge>
                    </filter>
                </defs>

                <g filter="url(#laptopOrbitGlow)">
                    <path d="M-30 270 C45 65 205 25 340 85 S570 100 710 15" stroke="url(#laptopOrbitOne)" strokeWidth="3" />
                    <path d="M-30 320 C65 110 210 75 355 125 S570 150 710 75" stroke="#C084FC" strokeWidth="2" />
                    <path d="M-30 370 C80 175 220 125 370 170 S590 220 710 135" stroke="#9333EA" strokeWidth="2" />
                    <path d="M-30 420 C90 260 230 200 390 225 S590 300 710 210" stroke="#D946EF" strokeWidth="2" />
                    <path d="M80 110 C190 5 370 20 510 95" stroke="#A855F7" strokeWidth="1.5" />
                    <path d="M390 400 C510 450 620 410 710 330" stroke="#D946EF" strokeWidth="2" />
                </g>

                <g filter="url(#laptopOrbitGlow)">
                    <circle cx="75" cy="120" r="4" fill="#F0ABFC" />
                    <circle cx="145" cy="75" r="3" fill="#C084FC" />
                    <circle cx="245" cy="48" r="3" fill="#E879F9" />
                    <circle cx="485" cy="85" r="4" fill="#C084FC" />
                    <circle cx="610" cy="160" r="3" fill="#F0ABFC" />
                    <circle cx="575" cy="365" r="4" fill="#E879F9" />
                    <circle cx="130" cy="390" r="3" fill="#C084FC" />
                    <circle cx="50" cy="310" r="4" fill="#E879F9" />
                </g>
            </svg>

            {/* Ground lighting */}
            <div className="absolute bottom-[48px] left-1/2 z-[1] h-12 w-[400px] -translate-x-1/2 rounded-full bg-purple-600/60 blur-[35px]" />
            <div className="absolute bottom-[45px] left-1/2 z-[1] h-8 w-[300px] -translate-x-1/2 rounded-full bg-blue-500/40 blur-[30px]" />

            {/* Three-quarter laptop: real 3D projection */}
            <svg
                className="relative z-10 w-full max-w-[550px] overflow-visible"
                viewBox="0 0 620 460"
                xmlns="http://www.w3.org/2000/svg"
                role="img"
                aria-label="Laptop showing the CodeVanta repository intelligence dashboard"
            >
                <defs>
                    <linearGradient id="lpDeck" x1="0" y1="0" x2="1" y2="1">
                        <stop offset="0" stopColor="#F3ECFF" />
                        <stop offset=".5" stopColor="#C4B6EA" />
                        <stop offset="1" stopColor="#8E7CC2" />
                    </linearGradient>
                    <linearGradient id="lpDisplay" x1="0" y1="0" x2="1" y2="1">
                        <stop offset="0" stopColor="#3C66E6" />
                        <stop offset=".5" stopColor="#262F9E" />
                        <stop offset="1" stopColor="#120E52" />
                    </linearGradient>
                    <linearGradient id="lpSpill" x1="0" y1="0" x2="0" y2="1">
                        <stop offset="0" stopColor="#7C5CFF" stopOpacity=".4" />
                        <stop offset=".5" stopColor="#7C5CFF" stopOpacity="0" />
                    </linearGradient>
                    <linearGradient id="lpSheen" x1="0" y1="0" x2="1" y2="1">
                        <stop offset="0" stopColor="#FFFFFF" stopOpacity=".3" />
                        <stop offset=".45" stopColor="#FFFFFF" stopOpacity="0" />
                        <stop offset="1" stopColor="#F0ABFC" stopOpacity=".18" />
                    </linearGradient>
                    <linearGradient id="lpPad" x1="0" y1="0" x2="1" y2="1">
                        <stop offset="0" stopColor="#4B4278" />
                        <stop offset="1" stopColor="#2A2350" />
                    </linearGradient>
                    <radialGradient id="lpScreenGlow">
                        <stop offset="0" stopColor="#A78BFA" stopOpacity=".55" />
                        <stop offset="1" stopColor="#A78BFA" stopOpacity="0" />
                    </radialGradient>
                    <filter id="lpBlurSm" x="-30%" y="-30%" width="160%" height="160%">
                        <feGaussianBlur stdDeviation="8" />
                    </filter>
                    <filter id="lpBlurLg" x="-40%" y="-40%" width="180%" height="180%">
                        <feGaussianBlur stdDeviation="18" />
                    </filter>
                    <clipPath id="lpDisplayClip">
                        <path d={path(dispPts)} />
                    </clipPath>
                    <clipPath id="lpWellClip">
                        <path d={path(wellPts)} />
                    </clipPath>
                </defs>

                {/* Floor shadow and purple under-glow */}
                <path d={path(shadowPts)} fill="#000000" opacity=".6" filter="url(#lpBlurSm)" />
                <path d={path(glowPts)} fill="#A855F7" opacity=".6" filter="url(#lpBlurLg)" />

                {/* Screen glow */}
                <path d={path(bezelPts)} fill="#8B5CF6" opacity=".5" filter="url(#lpBlurLg)" />

                {/* Base: side walls */}
                {baseSides.map((s, i) => (
                    <path key={`bs${i}`} d={s.d} fill={s.fill} stroke={s.fill} strokeWidth=".6" strokeLinejoin="round" />
                ))}

                {/* Base: top deck */}
                <path d={path(baseTop)} fill="url(#lpDeck)" />

                {/* Keyboard well with soft backlight */}
                <path d={path(wellPts)} fill="#14102F" stroke="#6E5BB0" strokeWidth=".8" strokeLinejoin="round" />
                <g clipPath="url(#lpWellClip)">
                    <path d={path(wellPts)} fill="#C026D3" opacity=".3" filter="url(#lpBlurSm)" />
                </g>

                {/* Keys */}
                {keys.map((k, i) => {
                    const y1 = T + KEY_H;
                    const i0 = KEY_I;
                    const left = [
                        P([k.x0, T, k.z1]),
                        P([k.x0, T, k.z0]),
                        P([k.x0 + i0, y1, k.z0 + i0]),
                        P([k.x0 + i0, y1, k.z1 - i0]),
                    ];
                    const front = [
                        P([k.x0, T, k.z1]),
                        P([k.x1, T, k.z1]),
                        P([k.x1 - i0, y1, k.z1 - i0]),
                        P([k.x0 + i0, y1, k.z1 - i0]),
                    ];
                    const top = [
                        P([k.x0 + i0, y1, k.z0 + i0]),
                        P([k.x1 - i0, y1, k.z0 + i0]),
                        P([k.x1 - i0, y1, k.z1 - i0]),
                        P([k.x0 + i0, y1, k.z1 - i0]),
                    ];
                    const topFill = `rgb(${mix([150, 136, 206], [206, 194, 244], (k.z0 + 80) / 95 + (-k.x0 / 600))})`;
                    return (
                        <g key={`k${i}`}>
                            <path d={path(left)} fill="#54448C" />
                            <path d={path(front)} fill="#6A59A4" />
                            <path d={path(top)} fill={topFill} stroke="#E6DEFA" strokeOpacity=".55" strokeWidth=".5" strokeLinejoin="round" />
                        </g>
                    );
                })}

                {/* Trackpad */}
                <path d={path(padPts)} fill="url(#lpPad)" stroke="#D2C5F6" strokeOpacity=".75" strokeWidth=".9" strokeLinejoin="round" />
                <path d={path(padPts)} fill="url(#lpSheen)" opacity=".5" />

                {/* Screen light spilling onto the deck, plus a soft reflection */}
                <path d={path(baseTop)} fill="url(#lpSpill)" />
                <path d={path(baseTop)} fill="url(#lpSheen)" opacity=".35" />

                {/* Deck edge highlight */}
                <path d={path(baseTop)} fill="none" stroke="#F8F3FF" strokeOpacity=".85" strokeWidth="1.2" strokeLinejoin="round" />

                {/* Ports on the left wall */}
                <path d={port(22, 34)} fill="#1B1432" stroke="#9B88CE" strokeWidth=".5" />
                <path d={port(41, 53)} fill="#1B1432" stroke="#9B88CE" strokeWidth=".5" />

                {/* Lid: visible edges */}
                {slabSides.map((s, i) => (
                    <path key={`ss${i}`} d={s.d} fill={s.fill} stroke={s.fill} strokeWidth=".6" strokeLinejoin="round" />
                ))}

                {/* Lid: bezel */}
                <path d={path(bezelPts)} fill="#080A1F" stroke="#C9B8FF" strokeOpacity=".6" strokeWidth="1" strokeLinejoin="round" />

                {/* Display */}
                <path d={path(dispPts)} fill="url(#lpDisplay)" />
                <g clipPath="url(#lpDisplayClip)">
                    <g transform={screenMatrix(0, 108)}>
                        <circle cx="0" cy="0" r="115" fill="url(#lpScreenGlow)" />
                        <circle cx="0" cy="0" r="43" fill="#101A50" stroke="#9A7AFF" strokeWidth="1.3" />
                        <g transform="scale(1.9) translate(-12 -12)" fill="#FFFFFF">
                            <path d="M12 .9a11.1 11.1 0 0 0-3.51 21.63c.55.1.76-.24.76-.54v-2.1c-3.1.68-3.76-1.32-3.76-1.32-.5-1.3-1.24-1.65-1.24-1.65-1.02-.7.08-.69.08-.69 1.13.08 1.72 1.16 1.72 1.16 1 .1.75 2.06 3.25 1.56.1-.73.4-1.22.7-1.5-2.48-.28-5.08-1.24-5.08-5.52 0-1.22.44-2.21 1.16-2.99-.12-.29-.5-1.42.11-2.95 0 0 .95-.3 3.05 1.14a10.6 10.6 0 0 1 5.55 0c2.1-1.44 3.04-1.14 3.04-1.14.61 1.53.23 2.66.12 2.95.72.78 1.15 1.77 1.15 2.99 0 4.29-2.6 5.24-5.09 5.52.4.35.75 1.03.75 2.08v3.08c0 .3.2.65.76.54A11.1 11.1 0 0 0 12 .9Z" />
                        </g>
                        <text
                            x="0"
                            y="66"
                            textAnchor="middle"
                            fill="#E9DFFF"
                            fontSize="8.5"
                            fontWeight="bold"
                            letterSpacing="2.4"
                        >
                            REPOSITORY INTELLIGENCE
                        </text>
                    </g>
                    <path d={sheen([[-141, SH - 10], [-92, SH - 10], [14, 17], [-35, 17]])} fill="#FFFFFF" opacity=".07" />
                    <path d={sheen([[-58, SH - 10], [-38, SH - 10], [68, 17], [48, 17]])} fill="#FFFFFF" opacity=".05" />
                </g>

                {/* Webcam */}
                <circle cx={f(cam[0])} cy={f(cam[1])} r="1.8" fill="#D9CBFF" opacity=".85" />

                {/* Hinge */}
                <path d={hingeLeft} fill="#3A2E66" stroke="#7B69B0" strokeWidth=".5" />
                <path d={hingeFront} fill="#54447F" stroke="#9684CB" strokeWidth=".5" />
                <path d={hingeTop} fill="#8573BB" stroke="#CFC1F2" strokeWidth=".6" strokeLinejoin="round" />
            </svg>

            {/* Floating feature cards */}
            <div className="absolute left-0 top-0 z-20 flex items-center gap-2 rounded-xl border border-emerald-400/60 bg-[#071a24]/95 px-3 py-2 shadow-[0_0_28px_rgba(16,185,129,.4)] backdrop-blur-xl sm:top-[31%] sm:gap-3 sm:px-4 sm:py-3">
                <Bug size={30} className="h-5 w-5 text-emerald-400 sm:h-[30px] sm:w-[30px]" strokeWidth={2.8} />
                <div>
                    <p className="whitespace-nowrap text-xs font-extrabold text-white sm:text-base">Bug Detection</p>
                    <p className="whitespace-nowrap text-[10px] font-bold text-emerald-300 sm:text-xs">Smart analysis</p>
                </div>
            </div>

            <div className="absolute right-0 top-0 z-20 flex items-center gap-2 rounded-xl border border-fuchsia-400/60 bg-[#1a1033]/95 px-3 py-2 shadow-[0_0_30px_rgba(217,70,239,.45)] backdrop-blur-xl sm:top-[8%] sm:gap-3 sm:px-4 sm:py-3">
                <Sparkles size={30} className="h-5 w-5 text-fuchsia-300 sm:h-[30px] sm:w-[30px]" strokeWidth={2.8} />
                <div>
                    <p className="whitespace-nowrap text-xs font-extrabold text-white sm:text-base">AI Code</p>
                    <p className="whitespace-nowrap text-xs font-extrabold text-white sm:text-base">Analysis</p>
                </div>
            </div>

            <div className="absolute bottom-0 left-0 z-20 flex items-center gap-2 rounded-xl border border-cyan-400/50 bg-[#071a2b]/95 px-3 py-2 shadow-[0_0_25px_rgba(34,211,238,.35)] backdrop-blur-xl sm:bottom-auto sm:left-auto sm:right-0 sm:top-[40%] sm:gap-3 sm:px-4 sm:py-3">
                <Wrench size={28} className="h-5 w-5 text-cyan-300 sm:h-7 sm:w-7" strokeWidth={2.8} />
                <p className="whitespace-nowrap text-xs font-extrabold text-white sm:text-base">Auto Fixes</p>
            </div>

            <div className="absolute bottom-0 right-0 z-20 flex items-center gap-2 rounded-xl border border-blue-400/50 bg-[#09172d]/95 px-3 py-2 shadow-[0_0_25px_rgba(59,130,246,.35)] backdrop-blur-xl sm:bottom-[12%] sm:gap-3 sm:px-4 sm:py-3">
                <BarChart3 size={29} className="h-5 w-5 text-blue-300 sm:h-[29px] sm:w-[29px]" strokeWidth={2.8} />
                <div>
                    <p className="whitespace-nowrap text-xs font-extrabold text-white sm:text-base">Health Reports</p>
                    <p className="whitespace-nowrap text-[10px] font-bold text-blue-200 sm:text-xs">Repository insights</p>
                </div>
            </div>
        </div>
    );
}


export default function Landing() {
    const features = [
        {
            title: "Bug Detection",
            description: "Identify potential bugs and code issues in your repositories.",
            icon: Bug,
            color: "text-emerald-400",
            glow: "hover:shadow-emerald-500/20",
            border: "hover:border-emerald-400/60",
        },
        {
            title: "AI Code Review",
            description: "Get intelligent feedback and suggestions on your code.",
            icon: Sparkles,
            color: "text-fuchsia-400",
            glow: "hover:shadow-fuchsia-500/20",
            border: "hover:border-fuchsia-400/60",
        },
        {
            title: "Auto Fixes",
            description: "Discover suggested improvements and fixes for your code.",
            icon: Wrench,
            color: "text-cyan-400",
            glow: "hover:shadow-cyan-500/20",
            border: "hover:border-cyan-400/60",
        },
        {
            title: "Health Reports",
            description: "Monitor repository quality, performance and progress.",
            icon: BarChart3,
            color: "text-blue-400",
            glow: "hover:shadow-blue-500/20",
            border: "hover:border-blue-400/60",
        },
    ];

    return (
        <main className="min-h-screen overflow-hidden bg-[#050516] text-white">
            {/* HERO */}
            <section
                className="relative overflow-hidden"
                style={{
                    background: `
            radial-gradient(ellipse at 0% 55%, rgba(126,34,206,.50), transparent 38%),
            radial-gradient(ellipse at 25% 95%, rgba(147,51,234,.30), transparent 35%),
            radial-gradient(ellipse at 55% 45%, rgba(88,28,135,.18), transparent 38%),
            radial-gradient(ellipse at 100% 100%, rgba(37,99,235,.30), transparent 30%),
            linear-gradient(110deg, #03020d 0%, #08051b 48%, #03091b 100%)
          `,
                }}
            >
                <div className="absolute inset-0 bg-[radial-gradient(circle_at_50%_50%,transparent_0%,rgba(3,2,13,.2)_100%)]" />

                {/* Navbar */}
                <nav className="relative z-30 grid h-[76px] grid-cols-3 items-center border-b border-white/10 px-6 sm:px-10 lg:px-16">

                    {/* Empty left section to balance the navbar */}
                    <div />

                    {/* Center navigation links */}
                    <div className="hidden items-center justify-center gap-9 text-sm font-medium text-gray-300 md:flex">
                        <a href="#features" className="transition hover:text-fuchsia-300">Features</a>
                        <a href="#about" className="transition hover:text-fuchsia-300">About</a>
                        <a href="#pricing" className="transition hover:text-fuchsia-300">Pricing</a>
                        <a href="#docs" className="transition hover:text-fuchsia-300">Docs</a>
                    </div>

                    {/* Login on the right */}
                    <div className="flex justify-end">
                        <a
                            href="/login"
                            className="flex items-center gap-2 rounded-full bg-gradient-to-r from-violet-600 to-blue-600 px-6 py-3 text-sm font-bold shadow-[0_0_25px_rgba(124,58,237,.55)] transition hover:scale-105"
                        >
                            Login <ArrowRight size={16} />
                        </a>
                    </div>
                </nav>



                {/* Hero content */}
                <div className="relative z-10 mx-auto grid min-h-[590px] max-w-[1400px] items-center gap-4 px-6 py-12 sm:px-10 lg:grid-cols-[.9fr_1.1fr] lg:px-16">
                    <div className="relative z-20 max-w-[540px]">
                        <div className="mb-7 inline-flex items-center gap-2 rounded-full border border-violet-400/50 bg-violet-500/15 px-4 py-2 text-sm font-bold text-violet-200 shadow-[0_0_20px_rgba(139,92,246,.2)]">
                            <Sparkles size={16} />
                            AI-powered Code Intelligence
                        </div>

                        <h1 className="text-5xl font-black leading-[1.08] tracking-tight sm:text-6xl lg:text-[70px]">
                            Code<span className="bg-gradient-to-r from-[#a78bfa] via-[#c084fc] to-[#60a5fa] bg-clip-text text-transparent">Vanta</span>
                        </h1>

                        <h2 className="mt-5 text-2xl font-extrabold leading-tight sm:text-3xl">
                            Smarter Repositories.
                            <br />
                            Healthier Code.
                        </h2>

                        <p className="mt-5 max-w-[450px] text-base leading-7 text-gray-300 sm:text-lg">
                            An AI-powered platform to analyse, fix and maintain your GitHub repositories automatically.
                        </p>

                        <div className="mt-7 flex flex-wrap items-center gap-4">
                            <a
                                href="/login"
                                className="flex items-center gap-3 rounded-full bg-gradient-to-r from-violet-600 via-purple-600 to-blue-600 px-8 py-4 font-bold shadow-[0_0_30px_rgba(139,92,246,.65)] transition hover:scale-105"
                            >
                                Login <ArrowRight size={18} />
                            </a>

                            <a
                                href="#features"
                                className="flex items-center gap-2 rounded-full border border-violet-300/40 bg-white/5 px-7 py-4 font-semibold text-gray-200 transition hover:border-fuchsia-400 hover:bg-violet-500/15"
                            >
                                <Play size={16} className="text-violet-300" />
                                Learn More
                            </a>
                        </div>

                        {/* Trusted brands */}
                        <div className="mt-10">
                            <p className="mb-5 text-sm font-semibold text-gray-300 sm:text-base">
                                Trusted by Developers Worldwide
                            </p>

                            <div className="flex flex-wrap items-center gap-6 text-base font-extrabold text-gray-200 sm:gap-8 sm:text-lg">
                                <GithubLogo size={28} />

                                <div className="flex items-center gap-1.5">
                                    <span className="flex gap-[2px]">
                                        <span className="h-3 w-3 bg-orange-400" />
                                        <span className="h-3 w-3 bg-green-500" />
                                    </span>
                                    Microsoft
                                </div>

                                <div className="font-extrabold">
                                    <span className="text-blue-400">G</span>
                                    <span className="text-red-400">o</span>
                                    <span className="text-yellow-400">o</span>
                                    <span className="text-blue-400">g</span>
                                    <span className="text-green-400">l</span>
                                    <span className="text-red-400">e</span>
                                </div>

                                <div className="flex items-center gap-1">
                                    <span className="text-3xl font-normal text-blue-400">∞</span>
                                    Meta
                                </div>
                            </div>
                        </div>
                    </div>

                    <div className="relative z-10">
                        <LaptopIllustration />
                    </div>
                </div>

                <div className="absolute bottom-0 left-0 h-[2px] w-full bg-gradient-to-r from-transparent via-violet-500 to-blue-500 shadow-[0_0_20px_rgba(168,85,247,.8)]" />
            </section>

            {/* FEATURES SECTION - KEPT */}
            <section
                id="features"
                className="relative overflow-hidden border-t border-white/10 bg-gradient-to-b from-[#080b24] to-[#050516] px-6 py-20 sm:px-10 lg:px-16"
            >
                <div className="absolute left-1/2 top-0 h-[220px] w-[500px] -translate-x-1/2 rounded-full bg-violet-700/10 blur-[100px]" />

                <div className="relative z-10 mx-auto max-w-[1250px]">
                    <div className="mb-12 text-center">
                        <p className="mb-4 text-xs font-extrabold tracking-[5px] text-violet-300 sm:text-sm">
                            WHAT REP​​OPILOT OFFERS
                        </p>

                        <h2 className="text-3xl font-black sm:text-4xl lg:text-5xl">
                            Everything Your Repository Needs
                        </h2>

                        <p className="mx-auto mt-5 max-w-[700px] text-base leading-7 text-gray-400 sm:text-lg">
                            Analyse code, identify issues, review pull requests and understand repository health in one intelligent workspace.
                        </p>
                    </div>

                    <div className="grid gap-5 sm:grid-cols-2 lg:grid-cols-4">
                        {features.map((feature) => {
                            const Icon = feature.icon;

                            return (
                                <div
                                    key={feature.title}
                                    className={`group rounded-2xl border border-white/15 bg-gradient-to-br from-[#172449]/90 to-[#11142d]/90 p-7 shadow-lg transition duration-300 hover:-translate-y-2 hover:shadow-2xl ${feature.glow} ${feature.border}`}
                                >
                                    <div className={`mb-6 flex h-14 w-14 items-center justify-center rounded-xl border border-white/10 bg-white/5 ${feature.color}`}>
                                        <Icon size={30} strokeWidth={2.5} />
                                    </div>

                                    <h3 className="text-xl font-extrabold text-white">
                                        {feature.title}
                                    </h3>

                                    <p className="mt-3 text-sm leading-6 text-gray-300">
                                        {feature.description}
                                    </p>
                                </div>
                            );
                        })}
                    </div>
                </div>
            </section>

            <footer className="border-t border-white/10 bg-[#040411] px-6 py-7 text-center text-sm font-medium text-gray-400">
                © 2026 CodeVanta. Build Better. Code Smarter.
            </footer>
        </main>
    );
}
