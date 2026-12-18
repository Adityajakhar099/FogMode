import React, { useEffect, useRef } from "react";
import gsap from "gsap";

/**
 * Editorial themed vector artwork for the Interchange Waiting Lounge,
 * Retiring Rooms, Hotels & Station Dining section.
 * Matches FogMode's lavender/midnight-indigo/rose-magenta/blush-sun palette.
 */
export function WaitingLoungeArt() {
  const ref = useRef(null);

  useEffect(() => {
    if (!ref.current) return;
    if (typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) {
      return;
    }
    const ctx = gsap.context(() => {
      gsap.to(".wl-steam", {
        y: -9,
        opacity: 0.15,
        duration: 2.2,
        stagger: 0.45,
        repeat: -1,
        yoyo: true,
        ease: "sine.inOut"
      });
      gsap.to(".wl-glow", {
        scale: 1.07,
        transformOrigin: "center center",
        duration: 2.8,
        yoyo: true,
        repeat: -1,
        ease: "sine.inOut"
      });
      gsap.to(".wl-cloud", {
        x: 16,
        duration: 5.5,
        stagger: 0.9,
        yoyo: true,
        repeat: -1,
        ease: "sine.inOut"
      });
    }, ref);
    return () => ctx.revert();
  }, []);

  return (
    <div className="art-panel-wrap" ref={ref} aria-hidden="true">
      <svg className="art-panel-svg" viewBox="0 0 360 210" xmlns="http://www.w3.org/2000/svg">
        <defs>
          <linearGradient id="wlSky" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="var(--art-sky-top)" />
            <stop offset="100%" stopColor="var(--art-sky-bot)" />
          </linearGradient>
          <linearGradient id="wlSun" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#ff9db9" />
            <stop offset="100%" stopColor="#ffd1e0" />
          </linearGradient>
        </defs>

        <rect width="360" height="210" rx="16" fill="url(#wlSky)" />

        {/* Blush Sun / Moon Halo */}
        <circle className="wl-glow" cx="286" cy="64" r="38" fill="url(#wlSun)" opacity="0.65" />
        <circle cx="286" cy="64" r="24" fill="#ffc6d8" opacity="0.55" />

        {/* Soft drifting winter clouds */}
        <rect className="wl-cloud" x="28" y="34" width="76" height="10" rx="5" fill="#ffffff" opacity="0.55" />
        <rect className="wl-cloud" x="148" y="24" width="64" height="8" rx="4" fill="#ffffff" opacity="0.45" />

        {/* Distant lavender peaks */}
        <polygon points="0,168 62,88 134,168" fill="var(--art-mtn-1)" />
        <polygon points="104,168 190,74 278,168" fill="var(--art-mtn-2)" />
        <polygon points="228,168 308,92 360,168" fill="var(--art-mtn-1)" />

        {/* Boutique Station Hotel Building (left) */}
        <g>
          <rect x="34" y="84" width="96" height="84" rx="8" fill="#2d3486" />
          <rect x="34" y="84" width="96" height="12" rx="6" fill="#222769" />
          <rect x="52" y="72" width="60" height="14" rx="7" fill="#f22c66" />
          <text x="82" y="82" textAnchor="middle" fontSize="7.5" fontWeight="800" fill="#fff" fontFamily="Plus Jakarta Sans, sans-serif">
            STAY &amp; REST
          </text>
          {/* Warm glowing hotel rooms */}
          {[
            [46, 104], [74, 104], [102, 104],
            [46, 126], [74, 126], [102, 126]
          ].map(([wx, wy], i) => (
            <rect key={i} x={wx} y={wy} width="16" height="14" rx="3" fill={i % 2 === 0 ? "#fde68a" : "#c7d2fe"} />
          ))}
          {/* Arched hotel entrance */}
          <path d="M70,168 V152 A12,12 0 0,1 94,152 V168 Z" fill="#fde68a" />
        </g>

        {/* Station Café & Restaurant Pavilion (right) */}
        <g>
          <rect x="152" y="108" width="166" height="60" rx="8" fill="#3a439e" />
          {/* Striped rose & white café awning */}
          <path d="M146,108 L324,108 L318,122 L152,122 Z" fill="#f22c66" />
          {[164, 192, 220, 248, 276, 304].map((sx) => (
            <rect key={sx} x={sx} y="108" width="12" height="14" fill="#ffffff" opacity="0.9" />
          ))}
          {/* Wide glowing café windows */}
          <rect x="166" y="130" width="56" height="28" rx="5" fill="#fef3c7" opacity="0.92" />
          <rect x="234" y="130" width="68" height="28" rx="5" fill="#fef3c7" opacity="0.92" />

          {/* Stylized hot coffee / tea cup icon floating on café sign */}
          <g transform="translate(216, 62)">
            <circle cx="20" cy="22" r="22" fill="#282d75" stroke="#f22c66" strokeWidth="2" />
            <path d="M11,20 H27 V29 A6,6 0 0,1 21,35 H17 A6,6 0 0,1 11,29 Z" fill="#ffffff" />
            <path d="M27,22 H30 A3,3 0 0,1 30,28 H27" fill="none" stroke="#ffffff" strokeWidth="2" />
            <path className="wl-steam" d="M15,16 Q13,12 16,9" fill="none" stroke="#f99eb9" strokeWidth="1.8" strokeLinecap="round" />
            <path className="wl-steam" d="M21,15 Q19,11 22,8" fill="none" stroke="#fde68a" strokeWidth="1.8" strokeLinecap="round" />
          </g>
        </g>

        {/* Promenade ground deck */}
        <rect x="0" y="168" width="360" height="42" fill="#23296e" />
        <rect x="0" y="168" width="360" height="3" fill="#f22c66" />
        {/* Warm sidewalk lamp reflections */}
        <ellipse cx="82" cy="182" rx="34" ry="4" fill="#fde68a" opacity="0.28" />
        <ellipse cx="235" cy="182" rx="68" ry="4.5" fill="#fde68a" opacity="0.25" />
      </svg>
    </div>
  );
}

/**
 * Editorial themed vector artwork for the "Ask Fog Mode" Q&A Concierge section:
 * glowing fog-radar compass, miniature express train on arched rail, and floating chat bubbles.
 */
export function ConciergeArt() {
  const ref = useRef(null);

  useEffect(() => {
    if (!ref.current) return;
    if (typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) {
      return;
    }
    const ctx = gsap.context(() => {
      gsap.to(".qa-bubble", {
        y: -7,
        duration: 2.5,
        stagger: 0.55,
        yoyo: true,
        repeat: -1,
        ease: "sine.inOut"
      });
      gsap.to(".qa-radar-ring", {
        scale: 1.28,
        opacity: 0,
        transformOrigin: "center center",
        duration: 2.4,
        stagger: 0.8,
        repeat: -1,
        ease: "power1.out"
      });
      gsap.to(".qa-mini-train", {
        x: 26,
        duration: 4.2,
        yoyo: true,
        repeat: -1,
        ease: "sine.inOut"
      });
    }, ref);
    return () => ctx.revert();
  }, []);

  return (
    <div className="art-panel-wrap" ref={ref} aria-hidden="true">
      <svg className="art-panel-svg" viewBox="0 0 360 220" xmlns="http://www.w3.org/2000/svg">
        <defs>
          <linearGradient id="qaSky" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="var(--art-sky-top)" />
            <stop offset="100%" stopColor="var(--art-sky-bot)" />
          </linearGradient>
        </defs>

        <rect width="360" height="220" rx="16" fill="url(#qaSky)" />

        {/* Distant peaks */}
        <polygon points="0,178 86,84 176,178" fill="var(--art-mtn-1)" />
        <polygon points="150,178 252,66 360,178" fill="var(--art-mtn-2)" />

        {/* Pulsing Fog-Radar Compass Emblem */}
        <g transform="translate(180, 96)">
          <circle className="qa-radar-ring" cx="0" cy="0" r="38" fill="none" stroke="#f22c66" strokeWidth="2" opacity="0.65" />
          <circle className="qa-radar-ring" cx="0" cy="0" r="38" fill="none" stroke="#8a96f5" strokeWidth="1.5" opacity="0.5" />
          <circle cx="0" cy="0" r="34" fill="#282d75" />
          <circle cx="0" cy="0" r="24" fill="none" stroke="#8a96f5" strokeWidth="1.4" strokeDasharray="4 4" />
          <circle cx="0" cy="0" r="7" fill="#f22c66" />
          <path d="M0,-20 L5,-4 L0,-8 L-5,-4 Z" fill="#fde68a" />
          <path d="M0,20 L5,4 L0,8 L-5,4 Z" fill="#c7d2fe" />
        </g>

        {/* Floating Chat Question Bubble (top-left) */}
        <g className="qa-bubble">
          <rect x="26" y="30" width="118" height="36" rx="12" fill="#ffffff" stroke="#e3dff5" strokeWidth="1.5" />
          <rect x="40" y="42" width="66" height="5" rx="2.5" fill="#282d75" opacity="0.78" />
          <rect x="40" y="52" width="44" height="4.5" rx="2.2" fill="#9ea4cc" />
          <circle cx="124" cy="48" r="8" fill="#ffe4ec" />
          <text x="124" y="51.5" textAnchor="middle" fontSize="10" fontWeight="800" fill="#f22c66" fontFamily="Plus Jakarta Sans, sans-serif">
            ?
          </text>
        </g>

        {/* Floating Grounded Answer Bubble (right) */}
        <g className="qa-bubble">
          <rect x="218" y="44" width="118" height="42" rx="12" fill="#282d75" />
          <circle cx="236" cy="60" r="6" fill="#4ade80" />
          <rect x="248" y="55" width="74" height="5" rx="2.5" fill="#ffffff" />
          <rect x="248" y="66" width="54" height="4.5" rx="2.2" fill="#c7d2fe" />
          <rect x="230" y="75" width="90" height="3" rx="1.5" fill="#f22c66" />
        </g>

        {/* Miniature Express Train on Viaduct Base */}
        <g className="qa-mini-train">
          <path d="M110,174 C112,164 126,158 148,158 L226,158 L226,175 L110,175 Z" fill="#282d75" />
          <path d="M126,164 L226,164 L226,170 L122,170 Z" fill="#ffffff" />
          <rect x="126" y="170" width="100" height="2" fill="#f22c66" />
          {[142, 158, 174, 190, 206].map((wx) => (
            <rect key={wx} x={wx} y="165" width="10" height="4" rx="1" fill="#fde68a" />
          ))}
        </g>

        {/* Arched Viaduct Strip */}
        <path
          d="M0,176 H360 V220 H342 V202 A24,24 0 0,0 294,202 V220 H268 V202 A24,24 0 0,0 220,202 V220 H194 V202 A24,24 0 0,0 146,202 V220 H120 V202 A24,24 0 0,0 72,202 V220 H46 V202 A24,24 0 0,0 0,202 Z"
          fill="#23296e"
        />
        <rect x="0" y="175" width="360" height="2.5" fill="#f22c66" />
      </svg>
    </div>
  );
}
