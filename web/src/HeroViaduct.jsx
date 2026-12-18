import React, { useEffect, useRef } from "react";
import gsap from "gsap";

/**
 * Living GSAP railway hero scene:
 * - Small interchange station on the viaduct with glowing lamps, signboard,
 *   signal light, and waiting passengers.
 * - Train 1 glides in, halts for 2 seconds while passengers board, then departs;
 *   Train 2 follows from the back in a seamless continuous loop, halts 2s, and goes.
 * - Sunrise -> Sunset -> Moonrise cycle drives Light <-> Dark theme smoothly
 *   (or respects manual Light/Dark lock via `themeMode`).
 */
export default function HeroViaduct({ themeMode = "auto", isDark = false, onAutoThemeChange }) {
  const wrapRef = useRef(null);
  const onThemeRef = useRef(onAutoThemeChange);
  onThemeRef.current = onAutoThemeChange;

  // 1) Continuous 2-train station stop-and-go loop (GSAP timeline)
  useEffect(() => {
    if (!wrapRef.current) return;
    if (typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) {
      return;
    }

    const ctx = gsap.context(() => {
      // Ambient drifting fog, floating geometric facets, and twinkling stars
      gsap.to(".hero-diamond", {
        y: -8,
        duration: 2.9,
        stagger: 0.5,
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
        opacity: 0.25,
        scale: 0.7,
        transformOrigin: "center center",
        duration: 1.5,
        stagger: { each: 0.22, from: "random" },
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

      // Master 2-train station loop:
      // Train 1 (front track, right -> left): arrives -> stops 2s for passengers -> departs
      // Train 2 (back track, right -> left): enters behind Train 1 -> stops 2s for passengers -> departs
      gsap.set(".hero-train-1", { x: 1500 });
      gsap.set(".hero-train-2", { x: 1520 });
      gsap.set(".hero-door-glow-1, .hero-door-glow-2", { opacity: 0 });
      gsap.set(".hero-pax-group-1", { opacity: 1, y: 0 });
      gsap.set(".hero-pax-group-2", { opacity: 0, y: 4 });
      gsap.set(".hero-sig-green", { opacity: 0.18 });
      gsap.set(".hero-sig-amber", { opacity: 1 });

      const tl = gsap.timeline({ repeat: -1 });

      // --- TRAIN 1 ARRIVES AT STATION ---
      tl.to(".hero-train-1", { x: 470, duration: 2.5, ease: "power2.out" })
        // Doors open & glow for 2-second passenger boarding halt
        .to(".hero-door-glow-1", { opacity: 1, duration: 0.25 }, "+=0.05")
        .to(".hero-pax-group-1", { y: -4, opacity: 0, duration: 0.85, ease: "power1.in" }, "+=0.35")
        // Hold remainder of 2.0s stop, flip signal to green, close doors
        .to(".hero-sig-amber", { opacity: 0.2, duration: 0.2 }, "+=0.55")
        .to(".hero-sig-green", { opacity: 1, duration: 0.2 }, "<")
        .to(".hero-door-glow-1", { opacity: 0, duration: 0.2 }, "<")
        // Train 1 smoothly accelerates away to the left
        .to(".hero-train-1", { x: -760, duration: 2.3, ease: "power2.in" })
        // Reset signal to amber & bring next passengers onto platform while Train 2 approaches from behind
        .to(".hero-sig-green", { opacity: 0.18, duration: 0.2 }, "-=1.3")
        .to(".hero-sig-amber", { opacity: 1, duration: 0.2 }, "<")
        .to(".hero-pax-group-2", { opacity: 1, y: 0, duration: 0.5, ease: "power2.out" }, "-=1.1")

        // --- TRAIN 2 ENTERS FROM BACK TRACK IN LOOP ---
        .to(".hero-train-2", { x: 485, duration: 2.5, ease: "power2.out" }, "-=1.35")
        // Train 2 halts 2 seconds at the station for passengers
        .to(".hero-door-glow-2", { opacity: 1, duration: 0.25 }, "+=0.05")
        .to(".hero-pax-group-2", { y: -4, opacity: 0, duration: 0.85, ease: "power1.in" }, "+=0.35")
        .to(".hero-sig-amber", { opacity: 0.2, duration: 0.2 }, "+=0.55")
        .to(".hero-sig-green", { opacity: 1, duration: 0.2 }, "<")
        .to(".hero-door-glow-2", { opacity: 0, duration: 0.2 }, "<")
        // Train 2 departs to the left
        .to(".hero-train-2", { x: -760, duration: 2.3, ease: "power2.in" })
        // Reset both trains & platform passengers for seamless infinite loop
        .to(".hero-sig-green", { opacity: 0.18, duration: 0.2 }, "-=1.1")
        .to(".hero-sig-amber", { opacity: 1, duration: 0.2 }, "<")
        .to(".hero-pax-group-1", { opacity: 1, y: 0, duration: 0.45 }, "-=0.8")
        .set(".hero-train-1", { x: 1500 })
        .set(".hero-train-2", { x: 1520 });
    }, wrapRef);

    return () => ctx.revert();
  }, []);

  // 2) Sunrise / Sunset celestial arc driving Auto Light <-> Dark theme (or manual lock)
  useEffect(() => {
    if (!wrapRef.current) return;
    const reduced =
      typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;

    const ctx = gsap.context(() => {
      if (themeMode !== "auto" || reduced) {
        // Static celestial position matching locked theme
        gsap.to(".hero-sun", {
          y: isDark ? 155 : 0,
          opacity: isDark ? 0 : 1,
          scale: isDark ? 0.82 : 1,
          transformOrigin: "center center",
          duration: reduced ? 0.01 : 0.9,
          ease: "power2.inOut"
        });
        gsap.to(".hero-moon", {
          y: isDark ? 0 : 155,
          opacity: isDark ? 1 : 0,
          duration: reduced ? 0.01 : 0.9,
          ease: "power2.inOut"
        });
        gsap.to(".hero-stars-layer", {
          opacity: isDark ? 0.95 : 0,
          duration: reduced ? 0.01 : 0.8
        });
        return;
      }

      // Continuous cinematic Sunrise -> Day -> Sunset -> Night -> Sunrise loop (18s full cycle)
      gsap.set(".hero-sun", { y: 0, opacity: 1, scale: 1, transformOrigin: "center center" });
      gsap.set(".hero-moon", { y: 155, opacity: 0 });
      gsap.set(".hero-stars-layer", { opacity: 0 });

      const skyTl = gsap.timeline({ repeat: -1 });

      // Stay in bright morning/day for 5.5s with gentle sun breathing
      skyTl
        .call(() => onThemeRef.current?.(false))
        .to(".hero-sun", { scale: 1.05, duration: 2.6, yoyo: true, repeat: 1, ease: "sine.inOut" })
        // Sunset: sun sinks behind the mountains, dark theme activates, moon & stars rise
        .to(".hero-sun", { y: 155, opacity: 0, scale: 0.85, duration: 2.4, ease: "power2.inOut" })
        .call(() => onThemeRef.current?.(true), null, "-=1.35")
        .to(".hero-moon", { y: 0, opacity: 1, duration: 2.2, ease: "power2.out" }, "-=1.2")
        .to(".hero-stars-layer", { opacity: 0.95, duration: 1.8, ease: "power1.out" }, "-=1.6")
        // Hold peaceful winter night for 5.2s
        .to(".hero-moon", { y: -8, duration: 2.6, yoyo: true, repeat: 1, ease: "sine.inOut" })
        // Sunrise: moon sets, stars fade, blush sun rises back up & switches to light theme
        .to(".hero-stars-layer", { opacity: 0, duration: 1.4, ease: "power1.in" })
        .to(".hero-moon", { y: 155, opacity: 0, duration: 2.0, ease: "power2.in" }, "<")
        .call(() => onThemeRef.current?.(false), null, "-=1.1")
        .to(".hero-sun", { y: 0, opacity: 1, scale: 1, duration: 2.4, ease: "power2.out" }, "-=1.3");
    }, wrapRef);

    return () => ctx.revert();
  }, [themeMode, isDark]);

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
          <linearGradient id="fmMtnLight" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor={isDark ? "#2a3170" : "#d4dafc"} />
            <stop offset="100%" stopColor={isDark ? "#1e2458" : "#e8ebfc"} />
          </linearGradient>
          <linearGradient id="fmMtnMid" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor={isDark ? "#39428c" : "#9aa7ef"} />
            <stop offset="100%" stopColor={isDark ? "#242b66" : "#c9d1fa"} />
          </linearGradient>
          <linearGradient id="fmMtnDeep" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor={isDark ? "#4d58ad" : "#5663ba"} />
            <stop offset="100%" stopColor={isDark ? "#2d3578" : "#8895e4"} />
          </linearGradient>
          <linearGradient id="fmDiamond" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0%" stopColor={isDark ? "#4a54b5" : "#262c78"} />
            <stop offset="100%" stopColor={isDark ? "#2e3580" : "#464fa8"} />
          </linearGradient>
          <linearGradient id="fmBridge" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor={isDark ? "#1c2156" : "#2d3486"} />
            <stop offset="100%" stopColor={isDark ? "#141840" : "#252b74"} />
          </linearGradient>
          <linearGradient id="fmWater" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor={isDark ? "#222966" : "#6c7bd1"} />
            <stop offset="100%" stopColor={isDark ? "#141945" : "#4f5eb8"} />
          </linearGradient>
          <linearGradient id="fmFogMist" x1="0" y1="0" x2="1" y2="0">
            <stop offset="0%" stopColor={isDark ? "#9aa7ef" : "#ffffff"} stopOpacity="0" />
            <stop offset="50%" stopColor={isDark ? "#c7d0ff" : "#ffffff"} stopOpacity={isDark ? "0.26" : "0.62"} />
            <stop offset="100%" stopColor={isDark ? "#9aa7ef" : "#ffffff"} stopOpacity="0" />
          </linearGradient>
          <radialGradient id="fmLampGlow" cx="50%" cy="50%" r="50%">
            <stop offset="0%" stopColor="#fde68a" stopOpacity="0.85" />
            <stop offset="100%" stopColor="#fde68a" stopOpacity="0" />
          </radialGradient>
        </defs>

        {/* Crossfading Day / Night Sky */}
        <rect width="1440" height="340" fill="url(#fmSkyDay)" />
        <rect
          width="1440"
          height="340"
          fill="url(#fmSkyNight)"
          style={{ opacity: isDark ? 1 : 0, transition: "opacity 1.35s ease" }}
        />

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
          <path
            d="M1046,80 A28,28 0 1,0 1068,124 A22,22 0 1,1 1046,80 Z"
            fill="#fef3c7"
          />
        </g>

        {/* Back pastel geometric mountains */}
        <polygon points="-20,240 120,96 270,240" fill="url(#fmMtnLight)" />
        <polygon points="80,240 280,48 485,240" fill="url(#fmMtnLight)" />
        <polygon points="440,240 620,114 810,240" fill="url(#fmMtnLight)" />
        <polygon points="1090,240 1295,62 1470,240" fill="url(#fmMtnLight)" />

        {/* Mid periwinkle mountain silhouettes */}
        <polygon points="-10,240 60,136 165,240" fill="url(#fmMtnMid)" />
        <polygon points="215,240 365,126 520,240" fill="url(#fmMtnMid)" />
        <polygon points="730,240 905,112 1080,240" fill="url(#fmMtnMid)" />
        <polygon points="1180,240 1350,132 1460,240" fill="url(#fmMtnMid)" />

        {/* Signature geometric indigo diamond facets */}
        <polygon className="hero-diamond" points="154,96 200,138 158,182 112,140" fill="url(#fmDiamond)" opacity="0.92" />
        <polygon className="hero-diamond" points="502,162 544,200 502,238 460,200" fill="url(#fmDiamond)" opacity="0.95" />
        <polygon className="hero-diamond" points="1162,140 1202,176 1162,212 1122,176" fill="url(#fmDiamond)" opacity="0.9" />

        {/* Foreground subtle indigo hills */}
        <polygon points="300,240 410,162 520,240" fill="url(#fmMtnDeep)" opacity="0.45" />
        <polygon points="895,240 995,168 1110,240" fill="url(#fmMtnDeep)" opacity="0.35" />

        {/* Drifting winter fog wisps */}
        <g>
          <rect className="hero-fog-band" x="60" y="166" width="420" height="16" rx="8" fill="url(#fmFogMist)" />
          <rect className="hero-fog-band" x="620" y="152" width="380" height="14" rx="7" fill="url(#fmFogMist)" />
          <rect className="hero-fog-band" x="980" y="180" width="400" height="16" rx="8" fill="url(#fmFogMist)" />
        </g>

        {/* Overhead catenary poles & wires */}
        <g stroke={isDark ? "#6674cc" : "#2a317e"} strokeWidth="1.2" opacity="0.72" fill="none">
          <path d="M0,164 Q180,170 360,164 T720,164 T1080,164 T1440,164" />
          <path d="M0,176 Q180,179 360,176 T720,176 T1080,176 T1440,176" strokeWidth="0.9" />
          {[140, 390, 910, 1140, 1380].map((x) => (
            <g key={x}>
              <line x1={x} y1="154" x2={x} y2="222" strokeWidth="3.2" stroke={isDark ? "#515eb5" : "#2a317e"} />
              <line x1={x - 10} y1="164" x2={x + 12} y2="164" strokeWidth="2" stroke={isDark ? "#515eb5" : "#2a317e"} />
            </g>
          ))}
        </g>

        {/* === BACK TRACK: TRAIN 2 (Connecting Express entering from behind in loop) === */}
        <g className="hero-train-2" opacity="0.94">
          {/* Aerodynamic Lead Coach (slightly smaller / deeper track) */}
          <path
            d="M0,213 C2,201 20,192 52,188 L104,185 L368,185 L368,214 L0,214 Z"
            fill={isDark ? "#3b449c" : "#3a4299"}
          />
          <path
            d="M22,200 C36,194 56,191 80,191 L368,191 L368,205 L16,205 Z"
            fill={isDark ? "#e6e9ff" : "#ffffff"}
          />
          <rect x="28" y="205" width="340" height="2.4" fill="#38bdf8" />
          <path d="M26,198 C38,193 52,190 68,190 L64,199 L24,199 Z" fill="#23296e" />
          <ellipse cx="9" cy="206" rx="8" ry="3" fill={isDark ? "#fde68a" : "#ffd1e0"} />
          {[88, 116, 144, 172, 200, 228, 256, 284, 312, 340].map((wx) => (
            <rect
              key={wx}
              x={wx}
              y="194"
              width="19"
              height="8.5"
              rx="2"
              fill={isDark ? "#fde68a" : "#2d3486"}
              opacity={isDark ? "0.9" : "0.86"}
            />
          ))}
          {/* Glowing door indicators during 2s stop */}
          <rect className="hero-door-glow-2" x="108" y="191" width="7" height="22" rx="1.5" fill="#fde68a" />
          <rect className="hero-door-glow-2" x="248" y="191" width="7" height="22" rx="1.5" fill="#fde68a" />
          {/* Coach 2 */}
          <rect x="374" y="185" width="235" height="29" rx="3" fill={isDark ? "#3b449c" : "#3a4299"} />
          <rect x="374" y="191" width="235" height="14" fill={isDark ? "#e6e9ff" : "#ffffff"} />
          <rect x="374" y="205" width="235" height="2.4" fill="#38bdf8" />
          {[390, 418, 446, 474, 502, 530, 558, 586].map((wx) => (
            <rect
              key={wx}
              x={wx}
              y="194"
              width="19"
              height="8.5"
              rx="2"
              fill={isDark ? "#fde68a" : "#2d3486"}
              opacity={isDark ? "0.9" : "0.86"}
            />
          ))}
        </g>

        {/* === SMALL INTERCHANGE STATION ON THE VIADUCT (back shelter + lamps + signal) === */}
        <g className="hero-station">
          {/* Station shelter pillars & roof canopy */}
          <rect x="546" y="156" width="228" height="7" rx="3.5" fill={isDark ? "#3a439e" : "#282d75"} />
          <rect x="554" y="162" width="212" height="2.5" fill="#f22c66" />
          {[568, 660, 752].map((px) => (
            <rect key={px} x={px} y="164" width="5" height="53" fill={isDark ? "#4e58b8" : "#2d3486"} />
          ))}
          {/* Station Name Board */}
          <rect x="614" y="141" width="92" height="16" rx="4" fill={isDark ? "#f22c66" : "#282d75"} />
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
          {/* Warm overhead platform lamps (glow brightly at night) */}
          {[598, 660, 722].map((lx) => (
            <g key={lx}>
              <circle
                cx={lx}
                cy="172"
                r="22"
                fill="url(#fmLampGlow)"
                style={{ opacity: isDark ? 0.95 : 0.22, transition: "opacity 1.2s ease" }}
              />
              <circle cx={lx} cy="166" r="3" fill="#fde68a" />
            </g>
          ))}
          {/* Mini railway departure signal post (left of station) */}
          <rect x="524" y="162" width="4" height="55" fill={isDark ? "#5d68c7" : "#282d75"} />
          <rect x="519" y="154" width="14" height="24" rx="5" fill="#1b2054" />
          <circle className="hero-sig-amber" cx="526" cy="161" r="3.2" fill="#fbbf24" />
          <circle className="hero-sig-green" cx="526" cy="171" r="3.2" fill="#4ade80" />
          {/* Station bench */}
          <rect x="642" y="206" width="36" height="4" rx="1.5" fill={isDark ? "#7e89e0" : "#5a63b8"} />
          <rect x="646" y="210" width="3" height="6" fill={isDark ? "#7e89e0" : "#5a63b8"} />
          <rect x="671" y="210" width="3" height="6" fill={isDark ? "#7e89e0" : "#5a63b8"} />
        </g>

        {/* === FRONT TRACK: TRAIN 1 (Feeder Express — stops 2s at station then departs) === */}
        <g className="hero-train-1">
          <rect x="0" y="216" width="665" height="4" rx="2" fill="#1d225c" opacity="0.32" />
          {/* Lead aerodynamic locomotive */}
          <path
            d="M0,217 C2,203 22,192 60,187 L118,184 L402,184 L402,218 L0,218 Z"
            fill={isDark ? "#23296e" : "#272e7d"}
          />
          <path
            d="M24,202 C40,195 62,191 90,191 L402,191 L402,207 L18,207 Z"
            fill={isDark ? "#eef0ff" : "#ffffff"}
          />
          <rect x="32" y="207" width="370" height="2.8" fill="#f22c66" />
          <path d="M30,199 C42,193 60,190 77,190 L72,200 L28,200 Z" fill="#1e2462" />
          {/* Headlight cone (brighter at night!) */}
          <polygon
            points="6,208 -58,195 -58,220"
            fill="#fde68a"
            style={{ opacity: isDark ? 0.34 : 0.08, transition: "opacity 1s ease" }}
          />
          <ellipse cx="11" cy="209" rx="8" ry="3.2" fill={isDark ? "#fef08a" : "#ffd1e0"} />
          {/* Coach 1 windows */}
          {[96, 128, 160, 192, 224, 256, 288, 320, 352, 378].map((wx) => (
            <rect
              key={wx}
              x={wx}
              y="194"
              width="20"
              height="9.2"
              rx="2.2"
              fill={isDark ? "#fde68a" : "#2d3486"}
              opacity={isDark ? "0.94" : "0.88"}
            />
          ))}
          {/* Glowing boarding doors during 2s stop */}
          <rect className="hero-door-glow-1" x="118" y="191" width="8" height="25" rx="1.5" fill="#fde68a" />
          <rect className="hero-door-glow-1" x="278" y="191" width="8" height="25" rx="1.5" fill="#fde68a" />
          {/* Pantograph */}
          <polyline points="268,184 284,173 274,165" fill="none" stroke={isDark ? "#8b97eb" : "#2a317e"} strokeWidth="2" />
          <line x1="264" y1="165" x2="286" y2="165" stroke={isDark ? "#8b97eb" : "#2a317e"} strokeWidth="2.5" />
          {/* Coupling */}
          <rect x="402" y="187" width="8" height="30" fill="#181d52" />
          {/* Coach 2 */}
          <rect x="410" y="184" width="252" height="34" rx="3" fill={isDark ? "#23296e" : "#272e7d"} />
          <rect x="410" y="191" width="252" height="16" fill={isDark ? "#eef0ff" : "#ffffff"} />
          <rect x="410" y="207" width="252" height="2.8" fill="#f22c66" />
          {[426, 458, 490, 522, 554, 586, 618, 642].map((wx) => (
            <rect
              key={wx}
              x={wx}
              y="194"
              width="20"
              height="9.2"
              rx="2.2"
              fill={isDark ? "#fde68a" : "#2d3486"}
              opacity={isDark ? "0.94" : "0.88"}
            />
          ))}
        </g>

        {/* === FOREGROUND STATION PLATFORM DECK & WAITING PASSENGERS === */}
        <g>
          {/* Raised platform edge right at the station */}
          <rect x="540" y="213" width="240" height="6" rx="2" fill={isDark ? "#3c459e" : "#444da8"} />
          <rect x="542" y="213" width="236" height="1.8" fill="#fbbf24" opacity="0.85" />

          {/* Batch 1 passengers (board Train 1 during 2s stop) */}
          <g className="hero-pax-group-1">
            {[
              [588, "#f22c66"],
              [604, "#38bdf8"],
              [710, "#f22c66"]
            ].map(([px, coat], i) => (
              <g key={i}>
                <circle cx={px} cy="197" r="3.4" fill={isDark ? "#f8fafc" : "#282d75"} />
                <rect x={px - 3.5} y="201" width="7" height="12" rx="3" fill={coat} />
                {/* tiny suitcase */}
                <rect x={px + 4.5} y="206" width="4.5" height="7" rx="1" fill={isDark ? "#cbd5e1" : "#282d75"} />
              </g>
            ))}
          </g>

          {/* Batch 2 passengers (appear & board Train 2 during its 2s stop) */}
          <g className="hero-pax-group-2">
            {[
              [612, "#fbbf24"],
              [696, "#f22c66"],
              [726, "#38bdf8"]
            ].map(([px, coat], i) => (
              <g key={i}>
                <circle cx={px} cy="197" r="3.4" fill={isDark ? "#f8fafc" : "#282d75"} />
                <rect x={px - 3.5} y="201" width="7" height="12" rx="3" fill={coat} />
                <rect x={px + 4.5} y="206" width="4.5" height="7" rx="1" fill={isDark ? "#cbd5e1" : "#282d75"} />
              </g>
            ))}
          </g>
        </g>

        {/* Calm water strip visible through the arches */}
        <rect x="0" y="286" width="1440" height="54" fill="url(#fmWater)" />
        {/* Sun / Moon reflections on the water */}
        <g opacity={isDark ? "0.38" : "0.52"} fill={isDark ? "#fef3c7" : "#f9b0c7"}>
          <rect className="hero-water-glint" x="935" y="294" width="160" height="4" rx="2" />
          <rect className="hero-water-glint" x="960" y="304" width="128" height="3.5" rx="2" />
          <rect className="hero-water-glint" x="945" y="314" width="150" height="3" rx="1.5" />
          <rect className="hero-water-glint" x="980" y="324" width="90" height="3" rx="1.5" />
        </g>

        {/* Deep Indigo Multi-Arch Railway Viaduct Bridge */}
        <path
          d="M0,218 H1440 V340 H1410 V310 A75,75 0 0,0 1260,310 V340 H1210 V310 A75,75 0 0,0 1060,310 V340 H1010 V310 A75,75 0 0,0 860,310 V340 H810 V310 A75,75 0 0,0 660,310 V340 H610 V310 A75,75 0 0,0 460,310 V340 H410 V310 A75,75 0 0,0 260,310 V340 H210 V310 A75,75 0 0,0 60,310 V340 H0 Z"
          fill="url(#fmBridge)"
        />
        <rect x="0" y="216" width="1440" height="6" fill={isDark ? "#2f3785" : "#3a439e"} />
      </svg>
    </div>
  );
}
