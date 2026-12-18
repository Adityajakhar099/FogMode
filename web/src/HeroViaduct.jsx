import React, { useEffect, useRef } from "react";
import gsap from "gsap";

/**
 * Editorial vector railway artwork powered by GSAP:
 * - Spacious sky headroom (zero peak/moon clipping) with horizon mist glow,
 *   multi-ring blush sun (Light) / crescent moon + twinkling stars & shooting star (Dark).
 * - Two-tone faceted polygonal mountains, layered atmospheric winter fog,
 *   stylized pine treeline, and overhead catenary lines.
 * - Architectural glass-and-steel "FOG JUNCTION" pavilion station with curved roof,
 *   hanging lanterns, volumetric warm light pools, left & right signals, and passengers.
 * - Two opposite-direction express trains (Right->Left & Left->Right) with volumetric
 *   headlight beams, stopping 2 seconds at the station for boarding in a seamless loop.
 * - Deep multi-arch viaduct with recessed inner arch depth & shimmering water reflections.
 */
export default function HeroViaduct({ isDark = false }) {
  const wrapRef = useRef(null);
  const hasMountedThemeRef = useRef(false);

  // 1) Continuous 2-way opposite-direction train loop & living ambient scene
  useEffect(() => {
    if (!wrapRef.current) return;
    if (typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) {
      return;
    }

    const ctx = gsap.context(() => {
      // Ambient gentle motion
      gsap.to(".hero-diamond", {
        y: -7,
        duration: 3.1,
        stagger: 0.6,
        yoyo: true,
        repeat: -1,
        ease: "sine.inOut"
      });
      gsap.to(".hero-fog-band", {
        x: 38,
        duration: 7.2,
        stagger: 1.3,
        yoyo: true,
        repeat: -1,
        ease: "sine.inOut"
      });
      gsap.to(".hero-star", {
        opacity: 0.25,
        scale: 0.65,
        transformOrigin: "center center",
        duration: 1.7,
        stagger: { each: 0.18, from: "random" },
        yoyo: true,
        repeat: -1,
        ease: "sine.inOut"
      });
      gsap.to(".hero-water-glint", {
        scaleX: 1.15,
        transformOrigin: "center center",
        duration: 2.5,
        stagger: 0.28,
        yoyo: true,
        repeat: -1,
        ease: "sine.inOut"
      });

      // Occasional delicate shooting star across the upper night sky
      const shootTl = gsap.timeline({ repeat: -1, repeatDelay: 7.5 });
      shootTl
        .set(".hero-shooting-star", { x: 0, y: 0, opacity: 0 })
        .to(".hero-shooting-star", { opacity: 0.9, duration: 0.12 })
        .to(".hero-shooting-star", { x: 180, y: 58, opacity: 0, duration: 0.75, ease: "power2.in" });

      // Off-screen staging for both trains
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
        .to(".hero-sig-l-amber", { opacity: 0.18, duration: 0.2 }, "+=0.6")
        .to(".hero-sig-l-green", { opacity: 1, duration: 0.2 }, "<")
        .to(".hero-door-glow-1", { opacity: 0, duration: 0.2 }, "<")
        .to(".hero-train-1", { x: -760, duration: 2.4, ease: "power2.in" })
        .to(".hero-sig-l-green", { opacity: 0.16, duration: 0.2 }, "-=1.1")
        .to(".hero-sig-l-amber", { opacity: 1, duration: 0.2 }, "<")
        .to(".hero-pax-group-2", { opacity: 1, y: 0, duration: 0.5, ease: "power2.out" }, "-=0.9")

        // === TRAIN 2 (Back track: OPPOSITE direction Left -> Right) ===
        .to(".hero-train-2", { x: 380, duration: 2.6, ease: "power2.out" }, "-=1.1")
        // 2-second boarding halt at FOG JUNCTION
        .to(".hero-door-glow-2", { opacity: 1, duration: 0.25 }, "+=0.05")
        .to(".hero-pax-group-2", { y: -4, opacity: 0, duration: 0.85, ease: "power1.in" }, "+=0.3")
        .to(".hero-sig-r-amber", { opacity: 0.18, duration: 0.2 }, "+=0.6")
        .to(".hero-sig-r-green", { opacity: 1, duration: 0.2 }, "<")
        .to(".hero-door-glow-2", { opacity: 0, duration: 0.2 }, "<")
        .to(".hero-train-2", { x: 1560, duration: 2.4, ease: "power2.in" })
        .to(".hero-sig-r-green", { opacity: 0.16, duration: 0.2 }, "-=1.1")
        .to(".hero-sig-r-amber", { opacity: 1, duration: 0.2 }, "<")
        .to(".hero-pax-group-1", { opacity: 1, y: 0, duration: 0.45, ease: "power2.out" }, "-=0.8")
        .set(".hero-train-1", { x: 1520 })
        .set(".hero-train-2", { x: -720 });
    }, wrapRef);

    return () => ctx.revert();
  }, []);

  // 2) Sunrise / Sunset animation — ONLY runs when user toggles Light <-> Dark
  useEffect(() => {
    const el = wrapRef.current;
    if (!el) return;
    const reduced =
      typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    const instant = !hasMountedThemeRef.current || reduced;
    hasMountedThemeRef.current = true;

    const sun = el.querySelector(".hero-sun-group");
    const moon = el.querySelector(".hero-moon-group");
    const stars = el.querySelector(".hero-stars-layer");
    gsap.killTweensOf([sun, moon, stars]);

    if (isDark) {
      gsap.to(sun, {
        y: 185,
        opacity: 0,
        scale: 0.85,
        transformOrigin: "1050px 215px",
        duration: instant ? 0 : 1.15,
        ease: "power2.inOut"
      });
      gsap.to(moon, {
        y: 0,
        opacity: 1,
        duration: instant ? 0 : 1.15,
        delay: instant ? 0 : 0.18,
        ease: "power2.out"
      });
      gsap.to(stars, {
        opacity: 1,
        duration: instant ? 0 : 1.0,
        delay: instant ? 0 : 0.22
      });
    } else {
      gsap.to(stars, { opacity: 0, duration: instant ? 0 : 0.65 });
      gsap.to(moon, { y: 185, opacity: 0, duration: instant ? 0 : 1.0, ease: "power2.in" });
      gsap.to(sun, {
        y: 0,
        opacity: 1,
        scale: 1,
        transformOrigin: "1050px 215px",
        duration: instant ? 0 : 1.15,
        delay: instant ? 0 : 0.15,
        ease: "power2.out"
      });
    }
  }, [isDark]);

  return (
    <div className={`hero-art-wrap ${isDark ? "night-scene" : "day-scene"}`} ref={wrapRef} aria-hidden="true">
      <svg
        className="hero-art-svg"
        viewBox="0 0 1440 400"
        preserveAspectRatio="xMidYMax slice"
        xmlns="http://www.w3.org/2000/svg"
      >
        <defs>
          {/* Sky & horizon atmospheric glows */}
          <linearGradient id="fmSkyDay" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#faf9fe" stopOpacity="0" />
            <stop offset="45%" stopColor="#f3effd" stopOpacity="0.85" />
            <stop offset="100%" stopColor="#fae8f2" stopOpacity="1" />
          </linearGradient>
          <linearGradient id="fmSkyNight" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#12173d" stopOpacity="0" />
            <stop offset="45%" stopColor="#191f52" stopOpacity="0.85" />
            <stop offset="82%" stopColor="#262b6d" stopOpacity="1" />
            <stop offset="100%" stopColor="#3c2a6d" stopOpacity="1" />
          </linearGradient>
          <radialGradient id="fmHorizonGlowDay" cx="73%" cy="62%" r="42%">
            <stop offset="0%" stopColor="#ffb3cb" stopOpacity="0.42" />
            <stop offset="60%" stopColor="#d9d4ff" stopOpacity="0.16" />
            <stop offset="100%" stopColor="#ffffff" stopOpacity="0" />
          </radialGradient>
          <radialGradient id="fmHorizonGlowNight" cx="73%" cy="42%" r="44%">
            <stop offset="0%" stopColor="#6366f1" stopOpacity="0.28" />
            <stop offset="55%" stopColor="#f22c66" stopOpacity="0.12" />
            <stop offset="100%" stopColor="#0f1333" stopOpacity="0" />
          </radialGradient>

          {/* Celestial Sun & Moon gradients */}
          <linearGradient id="fmSunGrad" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#ff9db9" />
            <stop offset="100%" stopColor="#ffc8d9" />
          </linearGradient>
          <radialGradient id="fmSunHalo" cx="50%" cy="50%" r="50%">
            <stop offset="0%" stopColor="#ff9db9" stopOpacity="0.38" />
            <stop offset="100%" stopColor="#ff9db9" stopOpacity="0" />
          </radialGradient>
          <radialGradient id="fmMoonHalo" cx="50%" cy="50%" r="50%">
            <stop offset="0%" stopColor="#fef3c7" stopOpacity="0.34" />
            <stop offset="60%" stopColor="#a5b4fc" stopOpacity="0.12" />
            <stop offset="100%" stopColor="#fef3c7" stopOpacity="0" />
          </radialGradient>

          {/* Two-tone Faceted Mountains (Day) */}
          <linearGradient id="fmMtnBackL" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#dce2fe" />
            <stop offset="100%" stopColor="#eef0fe" />
          </linearGradient>
          <linearGradient id="fmMtnBackR" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#c6d0fb" />
            <stop offset="100%" stopColor="#e2e6fc" />
          </linearGradient>
          <linearGradient id="fmMtnMidL" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#aab5f5" />
            <stop offset="100%" stopColor="#d3dafc" />
          </linearGradient>
          <linearGradient id="fmMtnMidR" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#8594ea" />
            <stop offset="100%" stopColor="#bcc6f8" />
          </linearGradient>

          {/* Two-tone Faceted Mountains (Night) */}
          <linearGradient id="fmMtnBackNightL" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#2e367a" />
            <stop offset="100%" stopColor="#1e2459" />
          </linearGradient>
          <linearGradient id="fmMtnBackNightR" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#212863" />
            <stop offset="100%" stopColor="#161b47" />
          </linearGradient>
          <linearGradient id="fmMtnMidNightL" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#3d4799" />
            <stop offset="100%" stopColor="#252c69" />
          </linearGradient>
          <linearGradient id="fmMtnMidNightR" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#2b3378" />
            <stop offset="100%" stopColor="#1b2052" />
          </linearGradient>

          {/* Geometric Floating Diamonds */}
          <linearGradient id="fmDiamond" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0%" stopColor="#333c96" />
            <stop offset="100%" stopColor="#5a65c9" />
          </linearGradient>

          {/* Bridge & Water with arch shadow depth */}
          <linearGradient id="fmBridgeDay" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#2d3486" />
            <stop offset="100%" stopColor="#21276c" />
          </linearGradient>
          <linearGradient id="fmBridgeNight" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#1b2054" />
            <stop offset="100%" stopColor="#101438" />
          </linearGradient>
          <linearGradient id="fmWaterDay" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#7282d9" />
            <stop offset="100%" stopColor="#4c5bb8" />
          </linearGradient>
          <linearGradient id="fmWaterNight" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#242b6b" />
            <stop offset="100%" stopColor="#11153d" />
          </linearGradient>

          {/* Volumetric Headlight Beams (left & right soft fade!) */}
          <linearGradient id="fmBeamLeft" x1="1" y1="0.5" x2="0" y2="0.5">
            <stop offset="0%" stopColor="#fef08a" stopOpacity="0.65" />
            <stop offset="55%" stopColor="#fde68a" stopOpacity="0.2" />
            <stop offset="100%" stopColor="#fde68a" stopOpacity="0" />
          </linearGradient>
          <linearGradient id="fmBeamRight" x1="0" y1="0.5" x2="1" y2="0.5">
            <stop offset="0%" stopColor="#fef08a" stopOpacity="0.65" />
            <stop offset="55%" stopColor="#fde68a" stopOpacity="0.2" />
            <stop offset="100%" stopColor="#fde68a" stopOpacity="0" />
          </linearGradient>

          {/* Soft Station Lantern Volumetric Cone */}
          <linearGradient id="fmLampCone" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#fde68a" stopOpacity="0.52" />
            <stop offset="70%" stopColor="#fde68a" stopOpacity="0.14" />
            <stop offset="100%" stopColor="#fde68a" stopOpacity="0" />
          </linearGradient>

          {/* Soft Layered Fog Mist */}
          <linearGradient id="fmFogMist" x1="0" y1="0" x2="1" y2="0">
            <stop offset="0%" stopColor="#ffffff" stopOpacity="0" />
            <stop offset="30%" stopColor="#ffffff" stopOpacity="0.48" />
            <stop offset="70%" stopColor="#ffffff" stopOpacity="0.48" />
            <stop offset="100%" stopColor="#ffffff" stopOpacity="0" />
          </linearGradient>

          {/* Shooting Star Trail */}
          <linearGradient id="fmShootGrad" x1="0" y1="0" x2="1" y2="0.3">
            <stop offset="0%" stopColor="#ffffff" stopOpacity="0" />
            <stop offset="100%" stopColor="#fef3c7" stopOpacity="0.95" />
          </linearGradient>
        </defs>

        {/* Crossfading Atmospheric Sky (day fades out completely in dark mode — zero seam!) */}
        <rect width="1440" height="400" fill="url(#fmSkyDay)" className="hero-day-fade" />
        <rect width="1440" height="400" fill="url(#fmHorizonGlowDay)" className="hero-day-fade" />
        <rect width="1440" height="400" fill="url(#fmSkyNight)" className="hero-night-fade" />
        <rect width="1440" height="400" fill="url(#fmHorizonGlowNight)" className="hero-night-fade" />

        {/* Twinkling Stars & Delicate Shooting Star (Night only) */}
        <g className="hero-stars-layer">
          {[
            [95, 58, 1.9], [195, 92, 1.4], [290, 44, 2.2], [415, 76, 1.5],
            [535, 36, 2.0], [645, 82, 1.4], [760, 42, 2.1], [865, 68, 1.6],
            [965, 38, 1.9], [1165, 52, 2.2], [1255, 34, 1.7], [1355, 72, 2.0],
            [140, 128, 1.3], [610, 118, 1.4], [1215, 108, 1.5]
          ].map(([cx, cy, r], i) => (
            <circle key={i} className="hero-star" cx={cx} cy={cy} r={r} fill="#fff7d6" />
          ))}
          <line
            className="hero-shooting-star"
            x1="310"
            y1="42"
            x2="372"
            y2="62"
            stroke="url(#fmShootGrad)"
            strokeWidth="2"
            strokeLinecap="round"
          />
        </g>

        {/* Blush Rising Sun with multi-ring halo (Day) */}
        <g className="hero-sun-group">
          <circle cx="1050" cy="215" r="142" fill="url(#fmSunHalo)" />
          <circle cx="1050" cy="215" r="96" fill="url(#fmSunGrad)" />
          <circle cx="1050" cy="215" r="82" fill="#ffd4e2" opacity="0.28" />
        </g>

        {/* Luminous Crescent Moon with spacious headroom (Night — zero clipping!) */}
        <g className="hero-moon-group">
          <circle cx="1050" cy="112" r="78" fill="url(#fmMoonHalo)" />
          <circle cx="1050" cy="112" r="36" fill="#fef3c7" opacity="0.14" />
          <path d="M1056,82 A28,28 0 1,0 1078,128 A22.5,22.5 0 1,1 1056,82 Z" fill="#fef3c7" />
        </g>

        {/* === TWO-TONE FACETED MOUNTAINS (DAY) === */}
        <g>
          {/* Back peaks (with lit left + shaded right faces) */}
          <polygon points="-20,295 110,152 110,295" fill="url(#fmMtnBackL)" />
          <polygon points="110,152 245,295 110,295" fill="url(#fmMtnBackR)" />

          <polygon points="105,295 280,104 280,295" fill="url(#fmMtnBackL)" />
          <polygon points="280,104 460,295 280,295" fill="url(#fmMtnBackR)" />

          <polygon points="435,295 620,164 620,295" fill="url(#fmMtnBackL)" />
          <polygon points="620,164 805,295 620,295" fill="url(#fmMtnBackR)" />

          <polygon points="1070,295 1270,114 1270,295" fill="url(#fmMtnBackL)" />
          <polygon points="1270,114 1465,295 1270,295" fill="url(#fmMtnBackR)" />

          {/* Mid peaks */}
          <polygon points="-15,295 55,190 55,295" fill="url(#fmMtnMidL)" />
          <polygon points="55,190 155,295 55,295" fill="url(#fmMtnMidR)" />

          <polygon points="215,295 365,176 365,295" fill="url(#fmMtnMidL)" />
          <polygon points="365,176 515,295 365,295" fill="url(#fmMtnMidR)" />

          <polygon points="745,295 905,168 905,295" fill="url(#fmMtnMidL)" />
          <polygon points="905,168 1065,295 905,295" fill="url(#fmMtnMidR)" />

          <polygon points="1185,295 1350,188 1350,295" fill="url(#fmMtnMidL)" />
          <polygon points="1350,188 1470,295 1350,295" fill="url(#fmMtnMidR)" />
        </g>

        {/* === TWO-TONE FACETED MOUNTAINS (NIGHT — smooth GPU crossfade) === */}
        <g className="hero-night-fade">
          <polygon points="-20,295 110,152 110,295" fill="url(#fmMtnBackNightL)" />
          <polygon points="110,152 245,295 110,295" fill="url(#fmMtnBackNightR)" />

          <polygon points="105,295 280,104 280,295" fill="url(#fmMtnBackNightL)" />
          <polygon points="280,104 460,295 280,295" fill="url(#fmMtnBackNightR)" />

          <polygon points="435,295 620,164 620,295" fill="url(#fmMtnBackNightL)" />
          <polygon points="620,164 805,295 620,295" fill="url(#fmMtnBackNightR)" />

          <polygon points="1070,295 1270,114 1270,295" fill="url(#fmMtnBackNightL)" />
          <polygon points="1270,114 1465,295 1270,295" fill="url(#fmMtnBackNightR)" />

          <polygon points="-15,295 55,190 55,295" fill="url(#fmMtnMidNightL)" />
          <polygon points="55,190 155,295 55,295" fill="url(#fmMtnMidNightR)" />

          <polygon points="215,295 365,176 365,295" fill="url(#fmMtnMidNightL)" />
          <polygon points="365,176 515,295 365,295" fill="url(#fmMtnMidNightR)" />

          <polygon points="745,295 905,168 905,295" fill="url(#fmMtnMidNightL)" />
          <polygon points="905,168 1065,295 905,295" fill="url(#fmMtnMidNightR)" />

          <polygon points="1185,295 1350,188 1350,295" fill="url(#fmMtnMidNightL)" />
          <polygon points="1350,188 1470,295 1350,295" fill="url(#fmMtnMidNightR)" />
        </g>

        {/* Subtle geometric signature diamond accents */}
        <polygon className="hero-diamond" points="164,142 198,176 164,210 130,176" fill="url(#fmDiamond)" opacity="0.88" />
        <polygon className="hero-diamond" points="1152,190 1184,222 1152,254 1120,222" fill="url(#fmDiamond)" opacity="0.84" />

        {/* Stylized distant winter pine silhouettes along the valley edge */}
        <g className="hero-treeline">
          {[46, 68, 92, 412, 434, 868, 892, 914, 1290, 1316, 1344].map((tx, idx) => {
            const h = idx % 2 === 0 ? 28 : 22;
            return (
              <polygon
                key={tx}
                points={`${tx - 9},276 ${tx},${276 - h} ${tx + 9},276`}
                fill={idx % 2 === 0 ? "#4953ab" : "#3a4396"}
                opacity="0.55"
              />
            );
          })}
        </g>

        {/* Soft layered drifting winter fog bands */}
        <g opacity={isDark ? 0.34 : 0.85} style={{ transition: "opacity 1.2s ease" }}>
          <rect className="hero-fog-band" x="40" y="218" width="440" height="16" rx="8" fill="url(#fmFogMist)" />
          <rect className="hero-fog-band" x="590" y="204" width="410" height="14" rx="7" fill="url(#fmFogMist)" />
          <rect className="hero-fog-band" x="970" y="232" width="430" height="16" rx="8" fill="url(#fmFogMist)" />
        </g>

        {/* Overhead catenary poles & wires */}
        <g stroke="#505ab0" strokeWidth="1.15" opacity="0.68" fill="none">
          <path d="M0,222 Q180,228 360,222 T720,222 T1080,222 T1440,222" />
          <path d="M0,234 Q180,237 360,234 T720,234 T1080,234 T1440,234" strokeWidth="0.85" />
          {[140, 390, 920, 1150, 1380].map((x) => (
            <g key={x}>
              <line x1={x} y1="212" x2={x} y2="278" strokeWidth="3" stroke="#454fa6" />
              <line x1={x - 9} y1="222" x2={x + 11} y2="222" strokeWidth="1.8" stroke="#454fa6" />
            </g>
          ))}
        </g>

        {/* === BACK TRACK: TRAIN 2 (OPPOSITE DIRECTION: Left -> Right) === */}
        <g className="hero-train-2" opacity="0.96">
          <rect x="0" y="243" width="235" height="29" rx="3" fill="#3a4299" />
          <rect x="0" y="249" width="235" height="14" fill="#f3f5ff" />
          <rect x="0" y="263" width="235" height="2.4" fill="#38bdf8" />
          {[16, 44, 72, 100, 128, 156, 184, 212].map((wx) => (
            <rect key={wx} x={wx} y="252" width="19" height="8.5" rx="2" className="hero-train-window" />
          ))}
          <rect x="235" y="246" width="6" height="25" fill="#1d225c" />
          {/* Aerodynamic Locomotive pointing RIGHT */}
          <path
            d="M609,271 C607,259 589,250 557,246 L505,243 L241,243 L241,272 L609,272 Z"
            fill="#3a4299"
          />
          <path
            d="M587,258 C573,252 553,249 529,249 L241,249 L241,263 L593,263 Z"
            fill="#f3f5ff"
          />
          <rect x="241" y="263" width="340" height="2.4" fill="#38bdf8" />
          <path d="M583,256 C571,251 557,248 541,248 L545,257 L585,257 Z" fill="#1e2462" />
          {/* Soft Volumetric Headlight Beam shining RIGHT */}
          <polygon points="602,262 720,244 720,276 602,268" fill="url(#fmBeamRight)" className="hero-headlight-cone" />
          <ellipse cx="600" cy="264" rx="8" ry="3" fill="#fef08a" />
          {[258, 286, 314, 342, 370, 398, 426, 454, 482, 510].map((wx) => (
            <rect key={wx} x={wx} y="252" width="19" height="8.5" rx="2" className="hero-train-window" />
          ))}
          <rect className="hero-door-glow-2" x="306" y="249" width="7" height="22" rx="1.5" fill="#fde68a" />
          <rect className="hero-door-glow-2" x="446" y="249" width="7" height="22" rx="1.5" fill="#fde68a" />
        </g>

        {/* === ARCHITECTURAL INTERCHANGE STATION ("FOG JUNCTION") === */}
        <g className="hero-station">
          {/* Frosted glass waiting shelter backdrop */}
          <rect x="572" y="222" width="176" height="52" rx="4" fill="#8b97eb" opacity="0.16" />
          <line x1="616" y1="222" x2="616" y2="274" stroke="#8b97eb" strokeWidth="1" opacity="0.35" />
          <line x1="704" y1="222" x2="704" y2="274" stroke="#8b97eb" strokeWidth="1" opacity="0.35" />

          {/* Sweeping modern arched roof canopy */}
          <path
            d="M538,220 Q660,204 782,220 L778,225 Q660,211 542,225 Z"
            fill="#2d3486"
          />
          <path
            d="M546,223 Q660,210 774,223"
            fill="none"
            stroke="#f22c66"
            strokeWidth="2.5"
            strokeLinecap="round"
          />

          {/* Slender angled architectural columns */}
          <polygon points="566,221 572,221 569,274 564,274" fill="#3a439e" />
          <polygon points="657,214 663,214 663,274 657,274" fill="#3a439e" />
          <polygon points="748,221 754,221 756,274 751,274" fill="#3a439e" />

          {/* Sleek glowing station crest & digital PF board */}
          <rect x="610" y="192" width="100" height="18" rx="9" fill="#f22c66" />
          <text
            x="660"
            y="204"
            textAnchor="middle"
            fontSize="8.5"
            fontWeight="800"
            letterSpacing="1"
            fill="#ffffff"
            fontFamily="Plus Jakarta Sans, sans-serif"
          >
            FOG JUNCTION
          </text>

          {/* Hanging pendant lanterns + soft downward volumetric light cones */}
          {[596, 660, 724].map((lx) => (
            <g key={lx}>
              <line x1={lx} y1="217" x2={lx} y2="226" stroke="#727dd1" strokeWidth="1.2" />
              <polygon
                points={`${lx - 4},228 ${lx + 4},228 ${lx + 26},274 ${lx - 26},274`}
                fill="url(#fmLampCone)"
                className="hero-lamp-glow"
              />
              <ellipse cx={lx} cy="227" rx="4.5" ry="2.5" fill="#fef08a" />
            </g>
          ))}

          {/* Left Departure Signal (Train 1) */}
          <rect x="520" y="220" width="3.5" height="55" fill="#4650a8" />
          <rect x="515" y="212" width="13" height="23" rx="6" fill="#181d52" stroke="#4650a8" strokeWidth="1" />
          <circle className="hero-sig-l-amber" cx="521.5" cy="219" r="3" fill="#fbbf24" />
          <circle className="hero-sig-l-green" cx="521.5" cy="228.5" r="3" fill="#4ade80" />

          {/* Right Departure Signal (Train 2) */}
          <rect x="796" y="220" width="3.5" height="55" fill="#4650a8" />
          <rect x="791" y="212" width="13" height="23" rx="6" fill="#181d52" stroke="#4650a8" strokeWidth="1" />
          <circle className="hero-sig-r-amber" cx="797.5" cy="219" r="3" fill="#fbbf24" />
          <circle className="hero-sig-r-green" cx="797.5" cy="228.5" r="3" fill="#4ade80" />

          {/* Platform bench */}
          <rect x="641" y="264" width="38" height="3.8" rx="1.5" fill="#7c86d6" />
          <rect x="646" y="268" width="3" height="6" fill="#7c86d6" />
          <rect x="671" y="268" width="3" height="6" fill="#7c86d6" />
        </g>

        {/* === FRONT TRACK: TRAIN 1 (Right -> Left) === */}
        <g className="hero-train-1">
          <rect x="0" y="274" width="665" height="4" rx="2" fill="#1d225c" opacity="0.32" />
          <path
            d="M0,275 C2,261 22,250 60,245 L118,242 L402,242 L402,276 L0,276 Z"
            fill="#272e7d"
          />
          <path
            d="M24,260 C40,253 62,249 90,249 L402,249 L402,265 L18,265 Z"
            fill="#ffffff"
          />
          <rect x="32" y="265" width="370" height="2.8" fill="#f22c66" />
          <path d="M30,257 C42,251 60,248 77,248 L72,258 L28,258 Z" fill="#1e2462" />
          {/* Soft Volumetric Headlight Beam shining LEFT */}
          <polygon points="8,264 -116,246 -116,278 8,270" fill="url(#fmBeamLeft)" className="hero-headlight-cone" />
          <ellipse cx="11" cy="267" rx="8" ry="3.2" fill="#fef08a" />
          {[96, 128, 160, 192, 224, 256, 288, 320, 352, 378].map((wx) => (
            <rect key={wx} x={wx} y="252" width="20" height="9.2" rx="2.2" className="hero-train-window" />
          ))}
          <rect className="hero-door-glow-1" x="118" y="249" width="8" height="25" rx="1.5" fill="#fde68a" />
          <rect className="hero-door-glow-1" x="278" y="249" width="8" height="25" rx="1.5" fill="#fde68a" />
          <polyline points="268,242 284,231 274,223" fill="none" stroke="#626dc7" strokeWidth="2" />
          <line x1="264" y1="223" x2="286" y2="223" stroke="#626dc7" strokeWidth="2.5" />
          <rect x="402" y="245" width="8" height="30" fill="#181d52" />
          <rect x="410" y="242" width="252" height="34" rx="3" fill="#272e7d" />
          <rect x="410" y="249" width="252" height="16" fill="#ffffff" />
          <rect x="410" y="265" width="252" height="2.8" fill="#f22c66" />
          {[426, 458, 490, 522, 554, 586, 618, 642].map((wx) => (
            <rect key={wx} x={wx} y="252" width="20" height="9.2" rx="2.2" className="hero-train-window" />
          ))}
        </g>

        {/* === FOREGROUND PLATFORM DECK & WAITING PASSENGERS === */}
        <g>
          <rect x="538" y="271" width="244" height="6" rx="2" fill="#4650ab" />
          <rect x="540" y="271" width="240" height="1.8" fill="#fbbf24" opacity="0.9" />

          {/* Batch 1 passengers */}
          <g className="hero-pax-group-1">
            {[
              [588, "#f22c66"],
              [604, "#38bdf8"],
              [710, "#f22c66"]
            ].map(([px, coat], i) => (
              <g key={i}>
                <circle cx={px} cy="255" r="3.4" className="hero-pax-head" />
                <rect x={px - 3.5} y="259" width="7" height="12" rx="3" fill={coat} />
                <rect x={px + 4.5} y="264" width="4.5" height="7" rx="1" className="hero-pax-head" />
              </g>
            ))}
          </g>

          {/* Batch 2 passengers */}
          <g className="hero-pax-group-2">
            {[
              [612, "#fbbf24"],
              [696, "#f22c66"],
              [726, "#38bdf8"]
            ].map(([px, coat], i) => (
              <g key={i}>
                <circle cx={px} cy="255" r="3.4" className="hero-pax-head" />
                <rect x={px - 3.5} y="259" width="7" height="12" rx="3" fill={coat} />
                <rect x={px + 4.5} y="264" width="4.5" height="7" rx="1" className="hero-pax-head" />
              </g>
            ))}
          </g>
        </g>

        {/* === CALM WATER WITH SHIMMERING REFLECTIONS === */}
        <rect x="0" y="346" width="1440" height="54" fill="url(#fmWaterDay)" />
        <rect x="0" y="346" width="1440" height="54" fill="url(#fmWaterNight)" className="hero-night-fade" />

        {/* Celestial & warm station light water reflections */}
        <g opacity="0.46" fill="#f9b0c7">
          <rect className="hero-water-glint" x="945" y="354" width="170" height="3.8" rx="2" />
          <rect className="hero-water-glint" x="975" y="364" width="132" height="3.2" rx="1.6" />
          <rect className="hero-water-glint" x="955" y="374" width="154" height="2.8" rx="1.4" />
          <rect className="hero-water-glint" x="995" y="384" width="94" height="2.6" rx="1.3" />
        </g>
        <g className="hero-lamp-glow" fill="#fde68a">
          <rect className="hero-water-glint" x="620" y="356" width="84" height="3" rx="1.5" opacity="0.55" />
          <rect className="hero-water-glint" x="636" y="366" width="52" height="2.5" rx="1.2" opacity="0.4" />
        </g>

        {/* === MULTI-ARCH VIADUCT BRIDGE WITH INNER ARCH DEPTH === */}
        <path
          d="M0,276 H1440 V400 H1410 V368 A75,75 0 0,0 1260,368 V400 H1210 V368 A75,75 0 0,0 1060,368 V400 H1010 V368 A75,75 0 0,0 860,368 V400 H810 V368 A75,75 0 0,0 660,368 V400 H610 V368 A75,75 0 0,0 460,368 V400 H410 V368 A75,75 0 0,0 260,368 V400 H210 V368 A75,75 0 0,0 60,368 V400 H0 Z"
          fill="url(#fmBridgeDay)"
        />
        <path
          d="M0,276 H1440 V400 H1410 V368 A75,75 0 0,0 1260,368 V400 H1210 V368 A75,75 0 0,0 1060,368 V400 H1010 V368 A75,75 0 0,0 860,368 V400 H810 V368 A75,75 0 0,0 660,368 V400 H610 V368 A75,75 0 0,0 460,368 V400 H410 V368 A75,75 0 0,0 260,368 V400 H210 V368 A75,75 0 0,0 60,368 V400 H0 Z"
          fill="url(#fmBridgeNight)"
          className="hero-night-fade"
        />
        {/* Crisp top rail + recessed arch rim highlights */}
        <rect x="0" y="274" width="1440" height="5.5" fill="#3e47a3" />
        <rect x="0" y="279.5" width="1440" height="2" fill="#181d52" opacity="0.45" />
      </svg>
    </div>
  );
}
