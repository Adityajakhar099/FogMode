import React, { useEffect, useRef } from "react";
import gsap from "gsap";

/**
 * Glitch-free living GSAP railway hero scene:
 * - Small interchange station ("FOG JUNCTION") on the viaduct with glowing lamps,
 *   left & right departure signals, and waiting passengers.
 * - Train 1 (front track, Right -> Left): arrives -> halts 2s for boarding -> departs left.
 * - Train 2 (back track, OPPOSITE direction Left -> Right): arrives -> halts 2s -> departs right.
 * - Sunrise -> Sunset -> Moonrise cycle drives Light <-> Dark theme smoothly
 *   WITHOUT restarting the timeline on state updates.
 */
export default function HeroViaduct({ themeMode = "auto", isDark = false, onAutoThemeChange }) {
  const wrapRef = useRef(null);
  const onThemeRef = useRef(onAutoThemeChange);
  onThemeRef.current = onAutoThemeChange;

  // 1) Continuous 2-way opposite-direction train loop (runs once, never interrupted by theme changes)
  useEffect(() => {
    if (!wrapRef.current) return;
    if (typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) {
      return;
    }

    const ctx = gsap.context(() => {
      // Ambient smooth loops (GPU-accelerated transforms & opacity only)
      gsap.to(".hero-diamond", {
        y: -8,
        duration: 3.0,
        stagger: 0.55,
        yoyo: true,
        repeat: -1,
        ease: "sine.inOut"
      });
      gsap.to(".hero-fog-band", {
        x: 34,
        opacity: 0.82,
        duration: 6.4,
        stagger: 1.1,
        yoyo: true,
        repeat: -1,
        ease: "sine.inOut"
      });
      gsap.to(".hero-star", {
        opacity: 0.22,
        scale: 0.72,
        transformOrigin: "center center",
        duration: 1.6,
        stagger: { each: 0.2, from: "random" },
        yoyo: true,
        repeat: -1,
        ease: "sine.inOut"
      });
      gsap.to(".hero-water-glint", {
        scaleX: 1.14,
        transformOrigin: "center center",
        duration: 2.3,
        stagger: 0.3,
        yoyo: true,
        repeat: -1,
        ease: "sine.inOut"
      });

      // Initial off-screen staging (never pops on screen)
      gsap.set(".hero-train-1", { x: 1520, force3D: true });
      gsap.set(".hero-train-2", { x: -720, force3D: true });
      gsap.set(".hero-door-glow-1, .hero-door-glow-2", { opacity: 0 });
      gsap.set(".hero-pax-group-1", { opacity: 1, y: 0 });
      gsap.set(".hero-pax-group-2", { opacity: 0, y: 4 });
      gsap.set(".hero-sig-l-green, .hero-sig-r-green", { opacity: 0.16 });
      gsap.set(".hero-sig-l-amber, .hero-sig-r-amber", { opacity: 1 });

      const tl = gsap.timeline({ repeat: -1 });

      // === TRAIN 1 (Front track: Right -> Left) ===
      tl.to(".hero-train-1", { x: 470, duration: 2.6, ease: "power2.out" })
        // 2-second boarding halt at FOG JUNCTION
        .to(".hero-door-glow-1", { opacity: 1, duration: 0.25 }, "+=0.05")
        .to(".hero-pax-group-1", { y: -4, opacity: 0, duration: 0.85, ease: "power1.in" }, "+=0.3")
        // Flip left signal Amber -> Green & close doors at end of 2s halt
        .to(".hero-sig-l-amber", { opacity: 0.18, duration: 0.2 }, "+=0.6")
        .to(".hero-sig-l-green", { opacity: 1, duration: 0.2 }, "<")
        .to(".hero-door-glow-1", { opacity: 0, duration: 0.2 }, "<")
        // Train 1 accelerates cleanly off the left edge
        .to(".hero-train-1", { x: -760, duration: 2.4, ease: "power2.in" })
        // Reset left signal & bring Batch 2 passengers onto the platform
        .to(".hero-sig-l-green", { opacity: 0.16, duration: 0.2 }, "-=1.1")
        .to(".hero-sig-l-amber", { opacity: 1, duration: 0.2 }, "<")
        .to(".hero-pax-group-2", { opacity: 1, y: 0, duration: 0.5, ease: "power2.out" }, "-=0.9")

        // === TRAIN 2 (Back track: OPPOSITE direction Left -> Right) ===
        .to(".hero-train-2", { x: 380, duration: 2.6, ease: "power2.out" }, "-=1.1")
        // 2-second boarding halt at FOG JUNCTION
        .to(".hero-door-glow-2", { opacity: 1, duration: 0.25 }, "+=0.05")
        .to(".hero-pax-group-2", { y: -4, opacity: 0, duration: 0.85, ease: "power1.in" }, "+=0.3")
        // Flip right signal Amber -> Green & close doors at end of 2s halt
        .to(".hero-sig-r-amber", { opacity: 0.18, duration: 0.2 }, "+=0.6")
        .to(".hero-sig-r-green", { opacity: 1, duration: 0.2 }, "<")
        .to(".hero-door-glow-2", { opacity: 0, duration: 0.2 }, "<")
        // Train 2 accelerates cleanly off the right edge
        .to(".hero-train-2", { x: 1560, duration: 2.4, ease: "power2.in" })
        // Reset right signal & restore Batch 1 passengers; teleport trains off-screen for next cycle
        .to(".hero-sig-r-green", { opacity: 0.16, duration: 0.2 }, "-=1.1")
        .to(".hero-sig-r-amber", { opacity: 1, duration: 0.2 }, "<")
        .to(".hero-pax-group-1", { opacity: 1, y: 0, duration: 0.45, ease: "power2.out" }, "-=0.8")
        .set(".hero-train-1", { x: 1520 })
        .set(".hero-train-2", { x: -720 });
    }, wrapRef);

    return () => ctx.revert();
  }, []);

  // 2) Sunrise / Sunset cycle — ONLY depends on `themeMode` (NEVER on `isDark`, preventing restart glitch!)
  useEffect(() => {
    if (!wrapRef.current) return;
    const reduced =
      typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;

    const ctx = gsap.context(() => {
      if (themeMode === "light") {
        onThemeRef.current?.(false);
        gsap.to(".hero-sun", { y: 0, opacity: 1, scale: 1, duration: reduced ? 0.01 : 0.9, ease: "power2.out" });
        gsap.to(".hero-moon", { y: 165, opacity: 0, duration: reduced ? 0.01 : 0.9, ease: "power2.in" });
        gsap.to(".hero-stars-layer", { opacity: 0, duration: reduced ? 0.01 : 0.7 });
        return;
      }

      if (themeMode === "dark") {
        onThemeRef.current?.(true);
        gsap.to(".hero-sun", { y: 165, opacity: 0, scale: 0.85, duration: reduced ? 0.01 : 0.9, ease: "power2.in" });
        gsap.to(".hero-moon", { y: 0, opacity: 1, duration: reduced ? 0.01 : 0.9, ease: "power2.out" });
        gsap.to(".hero-stars-layer", { opacity: 0.95, duration: reduced ? 0.01 : 0.8 });
        return;
      }

      if (reduced) {
        onThemeRef.current?.(false);
        gsap.set(".hero-sun", { y: 0, opacity: 1, scale: 1 });
        gsap.set(".hero-moon", { y: 165, opacity: 0 });
        gsap.set(".hero-stars-layer", { opacity: 0 });
        return;
      }

      // Smooth continuous Auto Sunrise -> Day -> Sunset -> Night -> Sunrise loop (20s full cycle)
      gsap.set(".hero-sun", { y: 0, opacity: 1, scale: 1, transformOrigin: "center center" });
      gsap.set(".hero-moon", { y: 165, opacity: 0 });
      gsap.set(".hero-stars-layer", { opacity: 0 });

      const skyTl = gsap.timeline({ repeat: -1 });

      // Morning / Day (Light theme ~5.6s)
      skyTl
        .call(() => onThemeRef.current?.(false))
        .to(".hero-sun", { scale: 1.05, duration: 2.8, yoyo: true, repeat: 1, ease: "sine.inOut" })
        // Sunset: blush sun glides smoothly below the mountains -> Night (Dark theme)
        .to(".hero-sun", { y: 165, opacity: 0, scale: 0.86, duration: 2.5, ease: "power2.inOut" })
        .call(() => onThemeRef.current?.(true), null, "-=1.35")
        .to(".hero-moon", { y: 0, opacity: 1, duration: 2.3, ease: "power2.out" }, "-=1.2")
        .to(".hero-stars-layer", { opacity: 0.95, duration: 1.8, ease: "power1.out" }, "-=1.6")
        // Peaceful Winter Night (Dark theme ~5.6s)
        .to(".hero-moon", { y: -7, duration: 2.8, yoyo: true, repeat: 1, ease: "sine.inOut" })
        // Sunrise: moon & stars recede -> blush sun rises back up -> Day (Light theme)
        .to(".hero-stars-layer", { opacity: 0, duration: 1.5, ease: "power1.in" })
        .to(".hero-moon", { y: 165, opacity: 0, duration: 2.1, ease: "power2.in" }, "<")
        .call(() => onThemeRef.current?.(false), null, "-=1.1")
        .to(".hero-sun", { y: 0, opacity: 1, scale: 1, duration: 2.5, ease: "power2.out" }, "-=1.3");
    }, wrapRef);

    return () => ctx.revert();
  }, [themeMode]);

  return (
    <div className={`hero-art-wrap ${isDark ? "night-scene" : "day-scene"}`} ref={wrapRef} aria-hidden="true">
      <svg
        className="hero-art-svg"
        viewBox="0 0 1440 340"
        preserveAspectRatio="xMidYMax slice"
        xmlns="http://www.w3.org/2000/svg"
      >
        <defs>
          <linearGradient id="fmSkyDay" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#faf9fe" />
            <stop offset="100%" stopColor="#f2effb" />
          </linearGradient>
          <linearGradient id="fmSkyNight" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#0f1333" />
            <stop offset="65%" stopColor="#1b2154" />
            <stop offset="100%" stopColor="#282f73" />
          </linearGradient>
          <linearGradient id="fmSunGrad" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#f99eb9" />
            <stop offset="100%" stopColor="#f8bfd3" />
          </linearGradient>

          {/* Day mountain & bridge gradients */}
          <linearGradient id="fmMtnLightDay" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#d4dafc" />
            <stop offset="100%" stopColor="#e8ebfc" />
          </linearGradient>
          <linearGradient id="fmMtnMidDay" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#9aa7ef" />
            <stop offset="100%" stopColor="#c9d1fa" />
          </linearGradient>
          <linearGradient id="fmMtnDeepDay" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#5663ba" />
            <stop offset="100%" stopColor="#8895e4" />
          </linearGradient>

          {/* Night mountain gradients (crossfaded cleanly via GPU opacity!) */}
          <linearGradient id="fmMtnLightNight" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#2a3170" />
            <stop offset="100%" stopColor="#1e2458" />
          </linearGradient>
          <linearGradient id="fmMtnMidNight" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#39428c" />
            <stop offset="100%" stopColor="#242b66" />
          </linearGradient>
          <linearGradient id="fmMtnDeepNight" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#4d58ad" />
            <stop offset="100%" stopColor="#2d3578" />
          </linearGradient>

          <linearGradient id="fmDiamond" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0%" stopColor="#2e3588" />
            <stop offset="100%" stopColor="#4a54b5" />
          </linearGradient>
          <linearGradient id="fmBridgeDay" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#2d3486" />
            <stop offset="100%" stopColor="#252b74" />
          </linearGradient>
          <linearGradient id="fmBridgeNight" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#1c2156" />
            <stop offset="100%" stopColor="#13173d" />
          </linearGradient>
          <linearGradient id="fmWaterDay" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#6c7bd1" />
            <stop offset="100%" stopColor="#4f5eb8" />
          </linearGradient>
          <linearGradient id="fmWaterNight" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#222966" />
            <stop offset="100%" stopColor="#141945" />
          </linearGradient>
          <linearGradient id="fmFogMist" x1="0" y1="0" x2="1" y2="0">
            <stop offset="0%" stopColor="#ffffff" stopOpacity="0" />
            <stop offset="50%" stopColor="#ffffff" stopOpacity="0.52" />
            <stop offset="100%" stopColor="#ffffff" stopOpacity="0" />
          </linearGradient>
          <radialGradient id="fmLampGlow" cx="50%" cy="50%" r="50%">
            <stop offset="0%" stopColor="#fde68a" stopOpacity="0.9" />
            <stop offset="100%" stopColor="#fde68a" stopOpacity="0" />
          </radialGradient>
        </defs>

        {/* Crossfading Day / Night Sky */}
        <rect width="1440" height="340" fill="url(#fmSkyDay)" />
        <rect width="1440" height="340" fill="url(#fmSkyNight)" className="hero-night-fade" />

        {/* Twinkling Night Stars */}
        <g className="hero-stars-layer">
          {[
            [120, 38, 2.2], [240, 62, 1.6], [360, 28, 2.0], [490, 56, 1.5],
            [610, 32, 2.3], [740, 48, 1.8], [860, 26, 2.1], [950, 64, 1.6],
            [1150, 40, 2.2], [1260, 28, 1.7], [1370, 58, 2.0], [180, 92, 1.4],
            [680, 82, 1.5], [1080, 74, 1.8]
          ].map(([cx, cy, r], i) => (
            <circle key={i} className="hero-star" cx={cx} cy={cy} r={r} fill="#fff3c4" />
          ))}
        </g>

        {/* Blush Sun (rises for Light theme, sets for Dark theme) */}
        <circle className="hero-sun" cx="1040" cy="176" r="112" fill="url(#fmSunGrad)" />

        {/* Glowing Crescent Moon (rises for Dark theme) */}
        <g className="hero-moon">
          <circle cx="1040" cy="108" r="36" fill="#fef3c7" opacity="0.16" />
          <path d="M1046,80 A28,28 0 1,0 1068,124 A22,22 0 1,1 1046,80 Z" fill="#fef3c7" />
        </g>

        {/* Day Mountains */}
        <g>
          <polygon points="-20,240 120,96 270,240" fill="url(#fmMtnLightDay)" />
          <polygon points="80,240 280,48 485,240" fill="url(#fmMtnLightDay)" />
          <polygon points="440,240 620,114 810,240" fill="url(#fmMtnLightDay)" />
          <polygon points="1090,240 1295,62 1470,240" fill="url(#fmMtnLightDay)" />
          <polygon points="-10,240 60,136 165,240" fill="url(#fmMtnMidDay)" />
          <polygon points="215,240 365,126 520,240" fill="url(#fmMtnMidDay)" />
          <polygon points="730,240 905,112 1080,240" fill="url(#fmMtnMidDay)" />
          <polygon points="1180,240 1350,132 1460,240" fill="url(#fmMtnMidDay)" />
          <polygon points="300,240 410,162 520,240" fill="url(#fmMtnDeepDay)" opacity="0.45" />
          <polygon points="895,240 995,168 1110,240" fill="url(#fmMtnDeepDay)" opacity="0.35" />
        </g>

        {/* Night Mountains (silky GPU opacity crossfade — zero snap!) */}
        <g className="hero-night-fade">
          <polygon points="-20,240 120,96 270,240" fill="url(#fmMtnLightNight)" />
          <polygon points="80,240 280,48 485,240" fill="url(#fmMtnLightNight)" />
          <polygon points="440,240 620,114 810,240" fill="url(#fmMtnLightNight)" />
          <polygon points="1090,240 1295,62 1470,240" fill="url(#fmMtnLightNight)" />
          <polygon points="-10,240 60,136 165,240" fill="url(#fmMtnMidNight)" />
          <polygon points="215,240 365,126 520,240" fill="url(#fmMtnMidNight)" />
          <polygon points="730,240 905,112 1080,240" fill="url(#fmMtnMidNight)" />
          <polygon points="1180,240 1350,132 1460,240" fill="url(#fmMtnMidNight)" />
          <polygon points="300,240 410,162 520,240" fill="url(#fmMtnDeepNight)" opacity="0.45" />
          <polygon points="895,240 995,168 1110,240" fill="url(#fmMtnDeepNight)" opacity="0.35" />
        </g>

        {/* Signature geometric indigo diamond facets */}
        <polygon className="hero-diamond" points="154,96 200,138 158,182 112,140" fill="url(#fmDiamond)" opacity="0.92" />
        <polygon className="hero-diamond" points="502,162 544,200 502,238 460,200" fill="url(#fmDiamond)" opacity="0.95" />
        <polygon className="hero-diamond" points="1162,140 1202,176 1162,212 1122,176" fill="url(#fmDiamond)" opacity="0.9" />

        {/* Drifting winter fog wisps */}
        <g opacity={isDark ? 0.45 : 0.9} style={{ transition: "opacity 1.2s ease" }}>
          <rect className="hero-fog-band" x="60" y="166" width="420" height="16" rx="8" fill="url(#fmFogMist)" />
          <rect className="hero-fog-band" x="620" y="152" width="380" height="14" rx="7" fill="url(#fmFogMist)" />
          <rect className="hero-fog-band" x="980" y="180" width="400" height="16" rx="8" fill="url(#fmFogMist)" />
        </g>

        {/* Overhead catenary poles & wires */}
        <g stroke="#4c56ab" strokeWidth="1.2" opacity="0.72" fill="none">
          <path d="M0,164 Q180,170 360,164 T720,164 T1080,164 T1440,164" />
          <path d="M0,176 Q180,179 360,176 T720,176 T1080,176 T1440,176" strokeWidth="0.9" />
          {[140, 390, 910, 1140, 1380].map((x) => (
            <g key={x}>
              <line x1={x} y1="154" x2={x} y2="222" strokeWidth="3.2" stroke="#424c9e" />
              <line x1={x - 10} y1="164" x2={x + 12} y2="164" strokeWidth="2" stroke="#424c9e" />
            </g>
          ))}
        </g>

        {/* === BACK TRACK: TRAIN 2 (OPPOSITE DIRECTION: Left -> Right, nose facing RIGHT!) === */}
        <g className="hero-train-2" opacity="0.96">
          {/* Rear Coach 2 (on the left) */}
          <rect x="0" y="185" width="235" height="29" rx="3" fill="#3a4299" />
          <rect x="0" y="191" width="235" height="14" fill="#f3f5ff" />
          <rect x="0" y="205" width="235" height="2.4" fill="#38bdf8" />
          {[16, 44, 72, 100, 128, 156, 184, 212].map((wx) => (
            <rect key={wx} x={wx} y="194" width="19" height="8.5" rx="2" className="hero-train-window" />
          ))}
          {/* Coupling */}
          <rect x="235" y="188" width="6" height="25" fill="#1d225c" />
          {/* Lead Aerodynamic Locomotive (on the RIGHT, pointing right ->) */}
          <path
            d="M609,213 C607,201 589,192 557,188 L505,185 L241,185 L241,214 L609,214 Z"
            fill="#3a4299"
          />
          <path
            d="M587,200 C573,194 553,191 529,191 L241,191 L241,205 L593,205 Z"
            fill="#f3f5ff"
          />
          <rect x="241" y="205" width="340" height="2.4" fill="#38bdf8" />
          {/* Cockpit glass pointing right */}
          <path d="M583,198 C571,193 557,190 541,190 L545,199 L585,199 Z" fill="#1e2462" />
          {/* Headlight cone shining RIGHT */}
          <polygon points="603,206 664,194 664,218" fill="#fde68a" className="hero-headlight-cone" />
          <ellipse cx="600" cy="206" rx="8" ry="3" fill="#fef08a" />
          {/* Windows on Lead Coach */}
          {[258, 286, 314, 342, 370, 398, 426, 454, 482, 510].map((wx) => (
            <rect key={wx} x={wx} y="194" width="19" height="8.5" rx="2" className="hero-train-window" />
          ))}
          {/* Glowing boarding doors during 2s stop */}
          <rect className="hero-door-glow-2" x="306" y="191" width="7" height="22" rx="1.5" fill="#fde68a" />
          <rect className="hero-door-glow-2" x="446" y="191" width="7" height="22" rx="1.5" fill="#fde68a" />
        </g>

        {/* === SMALL INTERCHANGE STATION ON THE VIADUCT === */}
        <g className="hero-station">
          <rect x="546" y="156" width="228" height="7" rx="3.5" fill="#2d3486" />
          <rect x="554" y="162" width="212" height="2.5" fill="#f22c66" />
          {[568, 660, 752].map((px) => (
            <rect key={px} x={px} y="164" width="5" height="53" fill="#3a439e" />
          ))}
          {/* Station Signboard */}
          <rect x="614" y="141" width="92" height="16" rx="4" fill="#f22c66" />
          <text
            x="660"
            y="152"
            textAnchor="middle"
            fontSize="8.5"
            fontWeight="800"
            letterSpacing="0.8"
            fill="#ffffff"
            fontFamily="Plus Jakarta Sans, sans-serif"
          >
            FOG JUNCTION
          </text>
          {/* Warm platform lamps (glow brightly at night) */}
          {[598, 660, 722].map((lx) => (
            <g key={lx}>
              <circle cx={lx} cy="172" r="24" fill="url(#fmLampGlow)" className="hero-lamp-glow" />
              <circle cx={lx} cy="166" r="3" fill="#fde68a" />
            </g>
          ))}
          {/* Left Departure Signal (for Train 1 heading left) */}
          <rect x="524" y="162" width="4" height="55" fill="#3a439e" />
          <rect x="519" y="154" width="14" height="24" rx="5" fill="#1b2054" />
          <circle className="hero-sig-l-amber" cx="526" cy="161" r="3.2" fill="#fbbf24" />
          <circle className="hero-sig-l-green" cx="526" cy="171" r="3.2" fill="#4ade80" />
          {/* Right Departure Signal (for Train 2 heading right) */}
          <rect x="792" y="162" width="4" height="55" fill="#3a439e" />
          <rect x="787" y="154" width="14" height="24" rx="5" fill="#1b2054" />
          <circle className="hero-sig-r-amber" cx="794" cy="161" r="3.2" fill="#fbbf24" />
          <circle className="hero-sig-r-green" cx="794" cy="171" r="3.2" fill="#4ade80" />
          {/* Station bench */}
          <rect x="642" y="206" width="36" height="4" rx="1.5" fill="#6d76c9" />
          <rect x="646" y="210" width="3" height="6" fill="#6d76c9" />
          <rect x="671" y="210" width="3" height="6" fill="#6d76c9" />
        </g>

        {/* === FRONT TRACK: TRAIN 1 (Right -> Left, stops 2s at station then departs left) === */}
        <g className="hero-train-1">
          <rect x="0" y="216" width="665" height="4" rx="2" fill="#1d225c" opacity="0.32" />
          <path
            d="M0,217 C2,203 22,192 60,187 L118,184 L402,184 L402,218 L0,218 Z"
            fill="#272e7d"
          />
          <path
            d="M24,202 C40,195 62,191 90,191 L402,191 L402,207 L18,207 Z"
            fill="#ffffff"
          />
          <rect x="32" y="207" width="370" height="2.8" fill="#f22c66" />
          <path d="M30,199 C42,193 60,190 77,190 L72,200 L28,200 Z" fill="#1e2462" />
          {/* Headlight cone shining LEFT */}
          <polygon points="6,208 -58,195 -58,220" fill="#fde68a" className="hero-headlight-cone" />
          <ellipse cx="11" cy="209" rx="8" ry="3.2" fill="#fef08a" />
          {[96, 128, 160, 192, 224, 256, 288, 320, 352, 378].map((wx) => (
            <rect key={wx} x={wx} y="194" width="20" height="9.2" rx="2.2" className="hero-train-window" />
          ))}
          <rect className="hero-door-glow-1" x="118" y="191" width="8" height="25" rx="1.5" fill="#fde68a" />
          <rect className="hero-door-glow-1" x="278" y="191" width="8" height="25" rx="1.5" fill="#fde68a" />
          <polyline points="268,184 284,173 274,165" fill="none" stroke="#626dc7" strokeWidth="2" />
          <line x1="264" y1="165" x2="286" y2="165" stroke="#626dc7" strokeWidth="2.5" />
          <rect x="402" y="187" width="8" height="30" fill="#181d52" />
          <rect x="410" y="184" width="252" height="34" rx="3" fill="#272e7d" />
          <rect x="410" y="191" width="252" height="16" fill="#ffffff" />
          <rect x="410" y="207" width="252" height="2.8" fill="#f22c66" />
          {[426, 458, 490, 522, 554, 586, 618, 642].map((wx) => (
            <rect key={wx} x={wx} y="194" width="20" height="9.2" rx="2.2" className="hero-train-window" />
          ))}
        </g>

        {/* === FOREGROUND STATION PLATFORM DECK & WAITING PASSENGERS === */}
        <g>
          <rect x="540" y="213" width="240" height="6" rx="2" fill="#444da8" />
          <rect x="542" y="213" width="236" height="1.8" fill="#fbbf24" opacity="0.88" />

          {/* Batch 1 passengers (board Train 1 heading left) */}
          <g className="hero-pax-group-1">
            {[
              [588, "#f22c66"],
              [604, "#38bdf8"],
              [710, "#f22c66"]
            ].map(([px, coat], i) => (
              <g key={i}>
                <circle cx={px} cy="197" r="3.4" className="hero-pax-head" />
                <rect x={px - 3.5} y="201" width="7" height="12" rx="3" fill={coat} />
                <rect x={px + 4.5} y="206" width="4.5" height="7" rx="1" className="hero-pax-head" />
              </g>
            ))}
          </g>

          {/* Batch 2 passengers (board Train 2 heading right) */}
          <g className="hero-pax-group-2">
            {[
              [612, "#fbbf24"],
              [696, "#f22c66"],
              [726, "#38bdf8"]
            ].map(([px, coat], i) => (
              <g key={i}>
                <circle cx={px} cy="197" r="3.4" className="hero-pax-head" />
                <rect x={px - 3.5} y="201" width="7" height="12" rx="3" fill={coat} />
                <rect x={px + 4.5} y="206" width="4.5" height="7" rx="1" className="hero-pax-head" />
              </g>
            ))}
          </g>
        </g>

        {/* Calm water strip visible through the arches (smooth Day -> Night crossfade) */}
        <rect x="0" y="286" width="1440" height="54" fill="url(#fmWaterDay)" />
        <rect x="0" y="286" width="1440" height="54" fill="url(#fmWaterNight)" className="hero-night-fade" />

        {/* Reflections on the water */}
        <g opacity="0.48" fill="#f9b0c7">
          <rect className="hero-water-glint" x="935" y="294" width="160" height="4" rx="2" />
          <rect className="hero-water-glint" x="960" y="304" width="128" height="3.5" rx="2" />
          <rect className="hero-water-glint" x="945" y="314" width="150" height="3" rx="1.5" />
          <rect className="hero-water-glint" x="980" y="324" width="90" height="3" rx="1.5" />
        </g>

        {/* Deep Indigo Multi-Arch Railway Viaduct Bridge (smooth Day -> Night crossfade) */}
        <path
          d="M0,218 H1440 V340 H1410 V310 A75,75 0 0,0 1260,310 V340 H1210 V310 A75,75 0 0,0 1060,310 V340 H1010 V310 A75,75 0 0,0 860,310 V340 H810 V310 A75,75 0 0,0 660,310 V340 H610 V310 A75,75 0 0,0 460,310 V340 H410 V310 A75,75 0 0,0 260,310 V340 H210 V310 A75,75 0 0,0 60,310 V340 H0 Z"
          fill="url(#fmBridgeDay)"
        />
        <path
          d="M0,218 H1440 V340 H1410 V310 A75,75 0 0,0 1260,310 V340 H1210 V310 A75,75 0 0,0 1060,310 V340 H1010 V310 A75,75 0 0,0 860,310 V340 H810 V310 A75,75 0 0,0 660,310 V340 H610 V310 A75,75 0 0,0 460,310 V340 H410 V310 A75,75 0 0,0 260,310 V340 H210 V310 A75,75 0 0,0 60,310 V340 H0 Z"
          fill="url(#fmBridgeNight)"
          className="hero-night-fade"
        />
        <rect x="0" y="216" width="1440" height="6" fill="#3a439e" />
      </svg>
    </div>
  );
}
