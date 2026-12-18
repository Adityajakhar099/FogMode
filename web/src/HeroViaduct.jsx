import React, { useEffect, useRef } from "react";
import gsap from "gsap";

/**
 * Crisp editorial vector illustration powered by GSAP:
 * geometric lavender-indigo mountains, blush winter sun, drifting fog bands,
 * overhead catenary lines, aerodynamic express train gliding across an arched
 * railway viaduct over reflective water.
 */
export default function HeroViaduct() {
  const wrapRef = useRef(null);

  useEffect(() => {
    if (!wrapRef.current) return;
    if (typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) {
      return;
    }
    const ctx = gsap.context(() => {
      // Smooth train arrival glide onto the viaduct, then gentle living rail cruise
      gsap.fromTo(
        ".hero-train-group",
        { x: 260, opacity: 0.7 },
        {
          x: 0,
          opacity: 1,
          duration: 1.45,
          ease: "power3.out",
          onComplete: () => {
            gsap.to(".hero-train-group", {
              x: -28,
              duration: 5.5,
              yoyo: true,
              repeat: -1,
              ease: "sine.inOut"
            });
          }
        }
      );

      // Headlight subtle pulse
      gsap.to(".hero-train-headlight", {
        opacity: 0.45,
        duration: 1.1,
        yoyo: true,
        repeat: -1,
        ease: "sine.inOut"
      });

      // Blush sun warm breathing glow
      gsap.fromTo(
        ".hero-sun",
        { scale: 0.92, opacity: 0.85, transformOrigin: "center center" },
        {
          scale: 1.03,
          opacity: 1,
          duration: 3.4,
          yoyo: true,
          repeat: -1,
          ease: "sine.inOut"
        }
      );

      // Geometric indigo diamond facets gentle float
      gsap.to(".hero-diamond", {
        y: -8,
        duration: 2.8,
        stagger: 0.5,
        yoyo: true,
        repeat: -1,
        ease: "sine.inOut"
      });

      // Winter fog bands parallax drift
      gsap.to(".hero-fog-band", {
        x: 34,
        opacity: 0.85,
        duration: 6.2,
        stagger: 1.1,
        yoyo: true,
        repeat: -1,
        ease: "sine.inOut"
      });

      // Subtle sun reflection shimmer on water
      gsap.to(".hero-water-glint", {
        scaleX: 1.14,
        opacity: 0.7,
        transformOrigin: "center center",
        duration: 2.4,
        stagger: 0.35,
        yoyo: true,
        repeat: -1,
        ease: "sine.inOut"
      });
    }, wrapRef);

    return () => ctx.revert();
  }, []);

  return (
    <div className="hero-art-wrap" ref={wrapRef} aria-hidden="true">
      <svg
        className="hero-art-svg"
        viewBox="0 0 1440 340"
        preserveAspectRatio="xMidYMax slice"
        xmlns="http://www.w3.org/2000/svg"
      >
        <defs>
          <linearGradient id="fmSkyGrad" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#faf9fe" />
            <stop offset="100%" stopColor="#f2effb" />
          </linearGradient>
          <linearGradient id="fmSunGrad" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#f99eb9" />
            <stop offset="100%" stopColor="#f8bfd3" />
          </linearGradient>
          <linearGradient id="fmMtnLight" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#d4dafc" />
            <stop offset="100%" stopColor="#e8ebfc" />
          </linearGradient>
          <linearGradient id="fmMtnMid" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#9aa7ef" />
            <stop offset="100%" stopColor="#c9d1fa" />
          </linearGradient>
          <linearGradient id="fmMtnDeep" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#5663ba" />
            <stop offset="100%" stopColor="#8895e4" />
          </linearGradient>
          <linearGradient id="fmDiamond" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0%" stopColor="#262c78" />
            <stop offset="100%" stopColor="#464fa8" />
          </linearGradient>
          <linearGradient id="fmBridge" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#2d3486" />
            <stop offset="100%" stopColor="#252b74" />
          </linearGradient>
          <linearGradient id="fmWater" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#6c7bd1" />
            <stop offset="100%" stopColor="#4f5eb8" />
          </linearGradient>
          <linearGradient id="fmFogMist" x1="0" y1="0" x2="1" y2="0">
            <stop offset="0%" stopColor="#ffffff" stopOpacity="0" />
            <stop offset="50%" stopColor="#ffffff" stopOpacity="0.62" />
            <stop offset="100%" stopColor="#ffffff" stopOpacity="0" />
          </linearGradient>
        </defs>

        {/* Soft sky backdrop */}
        <rect width="1440" height="340" fill="url(#fmSkyGrad)" />

        {/* Blush rising sun behind right mountains */}
        <circle className="hero-sun" cx="1040" cy="182" r="118" fill="url(#fmSunGrad)" />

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
        <g stroke="#2a317e" strokeWidth="1.2" opacity="0.72" fill="none">
          <path d="M0,168 Q180,174 360,168 T720,168 T1080,168 T1440,168" />
          <path d="M0,180 Q180,183 360,180 T720,180 T1080,180 T1440,180" strokeWidth="0.9" />
          {[140, 390, 640, 890, 1140, 1380].map((x) => (
            <g key={x}>
              <line x1={x} y1="158" x2={x} y2="222" strokeWidth="3.5" stroke="#2a317e" />
              <line x1={x - 10} y1="168" x2={x + 12} y2="168" strokeWidth="2" stroke="#2a317e" />
            </g>
          ))}
        </g>

        {/* Modern Express Train gliding across the viaduct */}
        <g className="hero-train-group">
          <rect x="758" y="217" width="690" height="4" rx="2" fill="#1d225c" opacity="0.35" />
          <path
            d="M758,217 C760,203 780,192 818,187 L876,184 L1178,184 L1178,218 L758,218 Z"
            fill="#272e7d"
          />
          <path
            d="M782,202 C798,195 820,191 848,191 L1178,191 L1178,207 L776,207 Z"
            fill="#ffffff"
          />
          <rect x="790" y="207" width="388" height="2.6" fill="#f22c66" />
          <path d="M788,199 C800,193 818,190 835,190 L830,200 L786,200 Z" fill="#272e7d" />
          <ellipse className="hero-train-headlight" cx="769" cy="209" rx="9" ry="3.5" fill="#ffd1e0" />
          {[856, 888, 920, 952, 984, 1016, 1048, 1080, 1112, 1144].map((wx) => (
            <rect key={wx} x={wx} y="194" width="22" height="9.5" rx="2.5" fill="#2d3486" opacity="0.88" />
          ))}
          <polyline points="1038,184 1054,175 1044,169" fill="none" stroke="#2a317e" strokeWidth="2" />
          <line x1="1034" y1="169" x2="1056" y2="169" stroke="#2a317e" strokeWidth="2.5" />
          <rect x="1178" y="187" width="8" height="30" fill="#1d225c" />
          <rect x="1186" y="184" width="265" height="34" rx="3" fill="#272e7d" />
          <rect x="1186" y="191" width="265" height="16" fill="#ffffff" />
          <rect x="1186" y="207" width="265" height="2.6" fill="#f22c66" />
          {[1202, 1234, 1266, 1298, 1330, 1362, 1394, 1426].map((wx) => (
            <rect key={wx} x={wx} y="194" width="22" height="9.5" rx="2.5" fill="#2d3486" opacity="0.88" />
          ))}
        </g>

        {/* Calm water strip visible through the arches */}
        <rect x="0" y="286" width="1440" height="54" fill="url(#fmWater)" />
        {/* Blush sun reflections on the water */}
        <g opacity="0.52" fill="#f9b0c7">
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
        <rect x="0" y="216" width="1440" height="6" fill="#3a439e" />
      </svg>
    </div>
  );
}
