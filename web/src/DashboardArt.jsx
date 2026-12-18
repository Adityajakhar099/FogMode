import React, { useEffect, useRef } from "react";
import gsap from "gsap";

/**
 * Chapter 2 Centerpiece:
 * Interactive "Backup Departure Platforms" scene — 3 spacious, cleanly spaced
 * platforms where suggested onward trains wait to be selected.
 * IMPORTANT: Static positioning uses an outer <g transform="translate(x, y)">
 * while GSAP animates ONLY inner child <g> nodes so trains NEVER stack or collide.
 */
export function BackupPlatformArt({ stationCode = "CNB", options = [], selectedIdx = 0, onSelect }) {
  const ref = useRef(null);
  const visibleTrains = options.slice(0, 3);

  useEffect(() => {
    if (!ref.current) return;
    if (typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) {
      return;
    }
    const ctx = gsap.context(() => {
      // Smooth staggered arrival slide on INNER group (outer group keeps exact platform X,Y)
      gsap.fromTo(
        ".bp-train-enter",
        { x: -30, opacity: 0 },
        {
          x: 0,
          opacity: 1,
          duration: 0.75,
          stagger: 0.14,
          ease: "power3.out"
        }
      );

      // Gentle ambient idle suspension breathe
      gsap.to(".bp-train-breathe", {
        y: -1.3,
        duration: 2.0,
        stagger: 0.35,
        repeat: -1,
        yoyo: true,
        ease: "sine.inOut"
      });

      // Soft pulsing platform signal indicator
      gsap.to(".bp-sig-pulse", {
        opacity: 0.4,
        duration: 1.15,
        stagger: 0.3,
        repeat: -1,
        yoyo: true,
        ease: "sine.inOut"
      });

      // Soft drifting fog ribbons
      gsap.to(".bp-fog-wisp", {
        x: 24,
        duration: 6.5,
        stagger: 1.2,
        repeat: -1,
        yoyo: true,
        ease: "sine.inOut"
      });
    }, ref);
    return () => ctx.revert();
  }, [visibleTrains.length]);

  // Smoothly nudge the selected train slightly forward & illuminate its headlight beam
  useEffect(() => {
    if (!ref.current) return;
    if (typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) {
      return;
    }
    const ctx = gsap.context(() => {
      visibleTrains.forEach((_, idx) => {
        const isSel = idx === selectedIdx;
        gsap.to(`.bp-train-select-${idx}`, {
          x: isSel ? 8 : 0,
          duration: 0.4,
          ease: "power2.out"
        });
        gsap.to(`.bp-beam-${idx}`, {
          opacity: isSel ? 0.55 : 0.1,
          duration: 0.35,
          ease: "power2.out"
        });
      });
    }, ref);
    return () => ctx.revert();
  }, [selectedIdx, visibleTrains.length]);

  // Evenly spaced 3 platform bays across 960px width (each bay ~295px wide — zero overlap!)
  const slotConfigs = [
    { x: 28, y: 126, pf: "PF 1", accent: "#f22c66" },
    { x: 336, y: 126, pf: "PF 2", accent: "#6366f1" },
    { x: 644, y: 126, pf: "PF 3", accent: "#10b981" }
  ];

  return (
    <div className="art-pano-wrap" ref={ref}>
      <svg
        className="art-pano-svg"
        viewBox="0 0 960 256"
        xmlns="http://www.w3.org/2000/svg"
        role="img"
        aria-label={`Backup trains waiting on platforms at ${stationCode}`}
      >
        <defs>
          <linearGradient id="bpSky" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="var(--art-sky-top)" />
            <stop offset="100%" stopColor="var(--art-sky-bot)" />
          </linearGradient>
          <linearGradient id="bpSun" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#ff9db9" />
            <stop offset="100%" stopColor="#ffd6e5" />
          </linearGradient>
          <linearGradient id="bpHeadlight" x1="0" y1="0" x2="1" y2="0">
            <stop offset="0%" stopColor="#fde68a" stopOpacity="0.85" />
            <stop offset="100%" stopColor="#fde68a" stopOpacity="0" />
          </linearGradient>
        </defs>

        {/* Gradient Sky & Blush Sun */}
        <rect width="960" height="256" rx="18" fill="url(#bpSky)" />
        <circle cx="826" cy="70" r="42" fill="url(#bpSun)" opacity="0.58" />

        {/* Distant Faceted Peaks */}
        <polygon points="0,192 96,102 200,192" fill="var(--art-mtn-1)" />
        <polygon points="150,192 284,86 418,192" fill="var(--art-mtn-2)" />
        <polygon points="368,192 508,96 648,192" fill="var(--art-mtn-1)" />
        <polygon points="580,192 730,82 875,192" fill="var(--art-mtn-2)" />
        <polygon points="810,192 912,116 960,192" fill="var(--art-mtn-1)" />

        {/* Soft Drifting Winter Fog Ribbons (wrapped so transform stays clean) */}
        <g transform="translate(46, 62)">
          <rect className="bp-fog-wisp" x="0" y="0" width="140" height="9" rx="4.5" fill="#ffffff" opacity="0.4" />
        </g>
        <g transform="translate(420, 52)">
          <rect className="bp-fog-wisp" x="0" y="0" width="170" height="8" rx="4" fill="#ffffff" opacity="0.34" />
        </g>
        <g transform="translate(700, 84)">
          <rect className="bp-fog-wisp" x="0" y="0" width="128" height="8" rx="4" fill="#ffffff" opacity="0.35" />
        </g>

        {/* Sleek Overhead Junction Canopy */}
        <path d="M22,40 L938,40 L920,54 L40,54 Z" fill="#23296e" />
        <rect x="40" y="52" width="880" height="2.5" fill="#f22c66" />
        {/* Canopy Pillars neatly positioned BETWEEN the 3 platform bays */}
        {[316, 624].map((px) => (
          <g key={px}>
            <rect x={px - 3} y="54" width="6" height="138" fill="#2d3486" opacity="0.45" />
            <circle cx={px} cy="66" r="5" fill="#fde68a" opacity="0.85" />
          </g>
        ))}

        {/* Central Junction Header Sign */}
        <g transform="translate(332, 16)">
          <rect x="0" y="0" width="296" height="26" rx="13" fill="#282d75" stroke="#f22c66" strokeWidth="1.6" />
          <text
            x="148"
            y="17"
            textAnchor="middle"
            fontSize="10"
            fontWeight="800"
            letterSpacing="1.1"
            fill="#ffffff"
            fontFamily="Plus Jakarta Sans, sans-serif"
          >
            {stationCode} JUNCTION · BACKUP PLATFORMS
          </text>
        </g>

        {/* Overhead Catenary Lines */}
        <line x1="0" y1="112" x2="960" y2="112" stroke="#6366f1" strokeWidth="1" opacity="0.35" />
        <line x1="0" y1="119" x2="960" y2="119" stroke="#6366f1" strokeWidth="0.7" opacity="0.24" />

        {/* Platform Deck & Arched Viaduct Foundation */}
        <rect x="0" y="190" width="960" height="66" fill="#23296e" />
        <rect x="0" y="188" width="960" height="3.5" fill="#f22c66" />
        <line x1="20" y1="200" x2="940" y2="200" stroke="#fde68a" strokeWidth="2" strokeDasharray="14 10" opacity="0.65" />
        <path
          d="M0,218 H960 V256 H920 V240 A28,28 0 0,0 864,240 V256 H792 V240 A28,28 0 0,0 736,240 V256 H664 V240 A28,28 0 0,0 608,240 V256 H536 V240 A28,28 0 0,0 480,240 V256 H408 V240 A28,28 0 0,0 352,240 V256 H280 V240 A28,28 0 0,0 224,240 V256 H152 V240 A28,28 0 0,0 96,240 V256 H24 V240 A28,28 0 0,0 0,240 Z"
          fill="#191e56"
        />

        {/* Waiting Backup Trains — Each in its own dedicated bay! */}
        {visibleTrains.length > 0 ? (
          visibleTrains.map((opt, idx) => {
            const cfg = slotConfigs[idx] || slotConfigs[0];
            const isSel = idx === selectedIdx;
            return (
              /* OUTER static positioning group — NEVER touched by GSAP! */
              <g
                key={`${opt.train}-${idx}`}
                transform={`translate(${cfg.x}, ${cfg.y})`}
                onClick={() => onSelect?.(idx)}
                style={{ cursor: "pointer" }}
              >
                {/* Overhead Platform Board (fixed cleanly above each bay) */}
                <g transform="translate(36, -52)">
                  <line x1="28" y1="-20" x2="28" y2="0" stroke="#2d3486" strokeWidth="1.5" opacity="0.5" />
                  <line x1="138" y1="-20" x2="138" y2="0" stroke="#2d3486" strokeWidth="1.5" opacity="0.5" />
                  <rect
                    x="0"
                    y="0"
                    width="166"
                    height="28"
                    rx="9"
                    fill={isSel ? "#f22c66" : "#282d75"}
                    stroke={isSel ? "#fde68a" : "#8a96f5"}
                    strokeWidth={isSel ? "1.8" : "1.1"}
                  />
                  <text
                    x="13"
                    y="18"
                    fontSize="9.5"
                    fontWeight="800"
                    fill="#fde68a"
                    fontFamily="Plus Jakarta Sans, sans-serif"
                  >
                    {cfg.pf}
                  </text>
                  <text
                    x="48"
                    y="18"
                    fontSize="10.2"
                    fontWeight="800"
                    fill="#ffffff"
                    fontFamily="Plus Jakarta Sans, sans-serif"
                  >
                    {opt.depLabel} · #{opt.train}
                  </text>
                </g>

                {/* Signal Post cleanly to the right of each train nose */}
                <g transform="translate(262, 6)">
                  <rect x="0" y="0" width="4" height="56" fill="#1e235c" />
                  <rect x="-5" y="-2" width="14" height="25" rx="6" fill="#181d4d" stroke="#535fb0" strokeWidth="1" />
                  <circle
                    className="bp-sig-pulse"
                    cx="2"
                    cy="6"
                    r="3.5"
                    fill={isSel ? "#4ade80" : "#fbbf24"}
                  />
                  <circle cx="2" cy="16" r="2.8" fill={isSel ? "#166534" : "#f22c66"} opacity="0.55" />
                </g>

                {/* INNER GSAP animation wrapper for entrance & selection glide */}
                <g className="bp-train-enter">
                  <g className={`bp-train-select-${idx}`}>
                    {/* Volumetric Headlight Cone */}
                    <polygon
                      className={`bp-beam-${idx}`}
                      points="226,44 274,26 274,60"
                      fill="url(#bpHeadlight)"
                      opacity={isSel ? 0.55 : 0.1}
                    />

                    {/* Ambient breathing train body */}
                    <g className="bp-train-breathe">
                      {isSel && (
                        <rect
                          x="-4"
                          y="10"
                          width="238"
                          height="52"
                          rx="13"
                          fill="none"
                          stroke="#f22c66"
                          strokeWidth="2.2"
                          opacity="0.78"
                        />
                      )}
                      {/* Sleek Express Shell */}
                      <path
                        d="M4,18 C4,14 8,12 14,12 L196,12 C212,12 225,26 229,42 L229,56 L4,56 Z"
                        fill={isSel ? "#282d75" : "#3a439e"}
                      />
                      {/* Crisp White Express Band */}
                      <path d="M4,27 L218,27 L225,41 L4,41 Z" fill="#ffffff" opacity="0.96" />
                      {/* Signature Accent Speed Line */}
                      <rect x="4" y="41" width="224" height="4" fill={isSel ? "#f22c66" : cfg.accent} />
                      {/* Warm Illuminated Windows */}
                      {[16, 40, 64, 88, 112, 136, 160].map((wx) => (
                        <rect
                          key={wx}
                          x={wx}
                          y="29.5"
                          width="18"
                          height="9"
                          rx="2.5"
                          fill={isSel ? "#fde68a" : "#dbeafe"}
                        />
                      ))}
                      {/* Cab Windshield */}
                      <path d="M188,29 L214,29 L221,39 L188,39 Z" fill="#1e235c" />
                      {/* Headlight Lamp */}
                      <circle cx="224" cy="48" r="3.4" fill="#fde68a" />
                      {/* Wheels sitting cleanly on the rail */}
                      {[34, 58, 162, 186].map((cx) => (
                        <circle key={cx} cx={cx} cy="58" r="5" fill="#181d4d" stroke="#8a96f5" strokeWidth="1.5" />
                      ))}
                    </g>
                  </g>
                </g>

                {/* Active Platform Ready Pill neatly on the platform deck */}
                {isSel ? (
                  <g transform="translate(52, 72)">
                    <rect x="0" y="0" width="134" height="20" rx="10" fill="#4ade80" />
                    <text
                      x="67"
                      y="13.5"
                      textAnchor="middle"
                      fontSize="8.8"
                      fontWeight="800"
                      fill="#0f2f1f"
                      fontFamily="Plus Jakarta Sans, sans-serif"
                    >
                      SELECTED · READY
                    </text>
                  </g>
                ) : (
                  <g transform="translate(64, 72)">
                    <rect x="0" y="0" width="110" height="20" rx="10" fill="rgba(255,255,255,0.12)" stroke="rgba(255,255,255,0.22)" strokeWidth="1" />
                    <text
                      x="55"
                      y="13.5"
                      textAnchor="middle"
                      fontSize="8.2"
                      fontWeight="700"
                      fill="#dbe0ff"
                      fontFamily="Plus Jakarta Sans, sans-serif"
                    >
                      CLICK TO SELECT
                    </text>
                  </g>
                )}
              </g>
            );
          })
        ) : (
          <text
            x="480"
            y="152"
            textAnchor="middle"
            fontSize="14"
            fontWeight="700"
            fill="var(--navy)"
            fontFamily="Plus Jakarta Sans, sans-serif"
          >
            Monitoring {stationCode} departure boards for onward alternatives...
          </text>
        )}
      </svg>
    </div>
  );
}

/**
 * Chapter 3 Centerpiece:
 * Panoramic "Station Platform to Waiting Lounge, Hotel & Café Promenade"
 * with GSAP-animated passengers walking smoothly along the lit walkway
 * from the platform exit into the boutique hotel & café.
 */
export function StationPromenadeArt({ stationCode = "CNB" }) {
  const ref = useRef(null);

  useEffect(() => {
    if (!ref.current) return;
    if (typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) {
      return;
    }
    const ctx = gsap.context(() => {
      // Animate ONLY inner <g> x-offset so outer <g transform="translate(0, 158)"> keeps feet on ground!
      const walkers = [
        { cls: ".sp-walker-1", startX: 215, endX: 590, dur: 9.2, delay: 0 },
        { cls: ".sp-walker-2", startX: 225, endX: 615, dur: 11.0, delay: 3.1 },
        { cls: ".sp-walker-3", startX: 205, endX: 575, dur: 10.2, delay: 6.2 }
      ];
      walkers.forEach(({ cls, startX, endX, dur, delay }) => {
        gsap.fromTo(
          cls,
          { x: startX, opacity: 0 },
          {
            x: endX,
            opacity: 1,
            duration: dur,
            delay,
            repeat: -1,
            ease: "none",
            keyframes: {
              "0%": { opacity: 0 },
              "10%": { opacity: 1 },
              "86%": { opacity: 1 },
              "100%": { opacity: 0 }
            }
          }
        );
      });

      // Subtle cheerful walking bounce
      gsap.to(".sp-walker-bob", {
        y: -2.5,
        duration: 0.42,
        stagger: 0.14,
        repeat: -1,
        yoyo: true,
        ease: "sine.inOut"
      });

      // Rising café coffee steam
      gsap.to(".sp-steam", {
        y: -9,
        opacity: 0.15,
        duration: 2.2,
        stagger: 0.45,
        repeat: -1,
        yoyo: true,
        ease: "sine.inOut"
      });

      // Soft blush sun breathing halo
      gsap.to(".sp-sun-halo", {
        scale: 1.07,
        transformOrigin: "center center",
        duration: 3.1,
        repeat: -1,
        yoyo: true,
        ease: "sine.inOut"
      });

      gsap.to(".sp-cloud", {
        x: 20,
        duration: 6.2,
        stagger: 1.1,
        repeat: -1,
        yoyo: true,
        ease: "sine.inOut"
      });
    }, ref);
    return () => ctx.revert();
  }, []);

  return (
    <div className="art-pano-wrap" ref={ref} aria-hidden="true">
      <svg className="art-pano-svg" viewBox="0 0 960 250" xmlns="http://www.w3.org/2000/svg">
        <defs>
          <linearGradient id="spSky" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="var(--art-sky-top)" />
            <stop offset="100%" stopColor="var(--art-sky-bot)" />
          </linearGradient>
          <linearGradient id="spSun" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#ff9db9" />
            <stop offset="100%" stopColor="#ffd4e3" />
          </linearGradient>
        </defs>

        {/* Gradient Sky & Blush Sun */}
        <rect width="960" height="250" rx="18" fill="url(#spSky)" />
        <circle className="sp-sun-halo" cx="485" cy="74" r="46" fill="url(#spSun)" opacity="0.62" />
        <circle cx="485" cy="74" r="30" fill="#ffc6d8" opacity="0.52" />

        {/* Clouds (outer static group + inner animated rect) */}
        <g transform="translate(150, 34)">
          <rect className="sp-cloud" x="0" y="0" width="110" height="10" rx="5" fill="#ffffff" opacity="0.5" />
        </g>
        <g transform="translate(595, 28)">
          <rect className="sp-cloud" x="0" y="0" width="96" height="9" rx="4.5" fill="#ffffff" opacity="0.44" />
        </g>

        {/* Faceted Mountains */}
        <polygon points="0,196 115,98 240,196" fill="var(--art-mtn-1)" />
        <polygon points="185,196 340,78 492,196" fill="var(--art-mtn-2)" />
        <polygon points="435,196 588,92 735,196" fill="var(--art-mtn-1)" />
        <polygon points="670,196 825,84 960,196" fill="var(--art-mtn-2)" />

        {/* LEFT: STATION PLATFORM CANOPY & ARRIVED TRAIN */}
        <g>
          <path d="M12,92 L248,92 L238,106 L22,106 Z" fill="#23296e" />
          <rect x="22" y="104" width="216" height="3" fill="#f22c66" />
          <rect x="44" y="106" width="7" height="90" fill="#2d3486" />
          <rect x="206" y="106" width="7" height="90" fill="#2d3486" />

          <rect x="52" y="72" width="152" height="20" rx="10" fill="#282d75" stroke="#f22c66" strokeWidth="1.5" />
          <text
            x="128"
            y="85.5"
            textAnchor="middle"
            fontSize="8.8"
            fontWeight="800"
            fill="#ffffff"
            fontFamily="Plus Jakarta Sans, sans-serif"
          >
            {stationCode} PLATFORM EXIT →
          </text>

          {/* Parked Train Nose on Left */}
          <path d="M0,152 L148,152 C164,152 174,164 177,178 L177,194 L0,194 Z" fill="#2d3486" />
          <path d="M0,164 L168,164 L174,176 L0,176 Z" fill="#ffffff" />
          <rect x="0" y="176" width="175" height="3.5" fill="#f22c66" />
          {[16, 46, 76, 106, 134].map((wx) => (
            <rect key={wx} x={wx} y="166.5" width="21" height="7.5" rx="2" fill="#fde68a" />
          ))}

          {/* Exit Archway Silhouette */}
          <path d="M190,196 V142 A22,22 0 0,1 234,142 V196 Z" fill="#3a439e" opacity="0.28" />
        </g>

        {/* CENTER: LIT STATION-TO-LOUNGE PROMENADE WALKWAY */}
        <g>
          {/* Glowing Lampposts */}
          {[312, 434, 554].map((lx) => (
            <g key={lx}>
              <rect x={lx - 2} y="124" width="4" height="72" fill="#282d75" />
              <circle cx={lx} cy="122" r="7" fill="#fde68a" />
              <ellipse cx={lx} cy="122" rx="16" ry="12" fill="#fde68a" opacity="0.22" />
            </g>
          ))}

          {/* Directional Signpost */}
          <g transform="translate(362, 132)">
            <rect x="64" y="20" width="4" height="44" fill="#282d75" />
            <rect x="0" y="0" width="132" height="22" rx="11" fill="#f22c66" />
            <text
              x="66"
              y="14"
              textAnchor="middle"
              fontSize="8.2"
              fontWeight="800"
              fill="#ffffff"
              fontFamily="Plus Jakarta Sans, sans-serif"
            >
              LOUNGE · HOTEL · CAFÉ →
            </text>
          </g>

          {/* Animated Traveler 1: Rolling Suitcase (outer Y stays locked at 158!) */}
          <g transform="translate(0, 158)">
            <g className="sp-walker-1">
              <g className="sp-walker-bob">
                <rect x="-15" y="18" width="12" height="16" rx="3" fill="#f22c66" />
                <line x1="-7" y1="18" x2="2" y2="12" stroke="#282d75" strokeWidth="1.8" />
                <circle cx="-12" cy="36" r="2.2" fill="#181d4d" />
                <circle cx="-5" cy="36" r="2.2" fill="#181d4d" />
                <circle cx="8" cy="4" r="5" fill="#282d75" />
                <path d="M3,11 Q8,9 13,11 L15,24 L1,24 Z" fill="#3a439e" />
                <line x1="5" y1="24" x2="2" y2="36" stroke="#282d75" strokeWidth="2.8" strokeLinecap="round" />
                <line x1="11" y1="24" x2="15" y2="36" stroke="#282d75" strokeWidth="2.8" strokeLinecap="round" />
              </g>
            </g>
          </g>

          {/* Animated Traveler 2: Backpacker */}
          <g transform="translate(0, 160)">
            <g className="sp-walker-2">
              <g className="sp-walker-bob">
                <rect x="-5" y="10" width="7" height="12" rx="3" fill="#f99eb9" />
                <circle cx="7" cy="4" r="4.8" fill="#282d75" />
                <path d="M2,11 Q7,9 12,11 L13,23 L1,23 Z" fill="#f22c66" />
                <line x1="4" y1="23" x2="1" y2="34" stroke="#282d75" strokeWidth="2.6" strokeLinecap="round" />
                <line x1="10" y1="23" x2="14" y2="34" stroke="#282d75" strokeWidth="2.6" strokeLinecap="round" />
              </g>
            </g>
          </g>

          {/* Animated Traveler 3: Family Duo */}
          <g transform="translate(0, 159)">
            <g className="sp-walker-3">
              <g className="sp-walker-bob">
                <rect x="-14" y="19" width="11" height="14" rx="2.5" fill="#6366f1" />
                <circle cx="6" cy="4" r="4.8" fill="#282d75" />
                <path d="M1,11 Q6,9 11,11 L12,24 L0,24 Z" fill="#282d75" />
                <line x1="4" y1="24" x2="1" y2="35" stroke="#282d75" strokeWidth="2.6" strokeLinecap="round" />
                <line x1="9" y1="24" x2="13" y2="35" stroke="#282d75" strokeWidth="2.6" strokeLinecap="round" />
                <circle cx="22" cy="8" r="4" fill="#282d75" />
                <path d="M18,14 Q22,12 26,14 L27,25 L17,25 Z" fill="#f22c66" />
                <line x1="20" y1="25" x2="18" y2="35" stroke="#282d75" strokeWidth="2.2" strokeLinecap="round" />
                <line x1="24" y1="25" x2="27" y2="35" stroke="#282d75" strokeWidth="2.2" strokeLinecap="round" />
              </g>
            </g>
          </g>
        </g>

        {/* RIGHT: BOUTIQUE HOTEL, RETIRING ROOMS & STATION CAFÉ */}
        <g transform="translate(612, 0)">
          <rect x="0" y="64" width="144" height="132" rx="10" fill="#2d3486" />
          <rect x="0" y="64" width="144" height="14" rx="7" fill="#222769" />
          <rect x="26" y="48" width="92" height="18" rx="9" fill="#f22c66" />
          <text
            x="72"
            y="60"
            textAnchor="middle"
            fontSize="8.5"
            fontWeight="800"
            fill="#ffffff"
            fontFamily="Plus Jakarta Sans, sans-serif"
          >
            STAY &amp; REST
          </text>
          {[
            [18, 90], [60, 90], [102, 90],
            [18, 118], [60, 118], [102, 118],
            [18, 146], [102, 146]
          ].map(([wx, wy], i) => (
            <rect
              key={i}
              x={wx}
              y={wy}
              width="24"
              height="18"
              rx="4"
              fill={i % 2 === 0 ? "#fde68a" : "#c7d2fe"}
            />
          ))}
          <path d="M56,196 V164 A16,16 0 0,1 88,164 V196 Z" fill="#fde68a" />

          {/* Station Café & Restaurant Pavilion */}
          <g transform="translate(158, 108)">
            <rect x="0" y="14" width="166" height="74" rx="10" fill="#3a439e" />
            <path d="M-6,14 L172,14 L166,30 L0,30 Z" fill="#f22c66" />
            {[12, 40, 68, 96, 124, 150].map((sx) => (
              <rect key={sx} x={sx} y="14" width="13" height="16" fill="#ffffff" opacity="0.92" />
            ))}
            <rect x="14" y="40" width="60" height="34" rx="6" fill="#fef3c7" opacity="0.95" />
            <rect x="88" y="40" width="64" height="34" rx="6" fill="#fef3c7" opacity="0.95" />
            <g transform="translate(64, -40)">
              <circle cx="20" cy="22" r="22" fill="#282d75" stroke="#f22c66" strokeWidth="2.2" />
              <path d="M11,20 H27 V29 A6,6 0 0,1 21,35 H17 A6,6 0 0,1 11,29 Z" fill="#ffffff" />
              <path d="M27,22 H30 A3,3 0 0,1 30,28 H27" fill="none" stroke="#ffffff" strokeWidth="2" />
              <path className="sp-steam" d="M15,16 Q13,12 16,9" fill="none" stroke="#f99eb9" strokeWidth="2" strokeLinecap="round" />
              <path className="sp-steam" d="M21,15 Q19,11 22,8" fill="none" stroke="#fde68a" strokeWidth="2" strokeLinecap="round" />
            </g>
          </g>
        </g>

        {/* Promenade Ground Deck */}
        <rect x="0" y="196" width="960" height="54" fill="#23296e" />
        <rect x="0" y="194" width="960" height="3.5" fill="#f22c66" />
        <ellipse cx="312" cy="212" rx="34" ry="4" fill="#fde68a" opacity="0.26" />
        <ellipse cx="434" cy="212" rx="34" ry="4" fill="#fde68a" opacity="0.26" />
        <ellipse cx="554" cy="212" rx="34" ry="4" fill="#fde68a" opacity="0.26" />
        <ellipse cx="684" cy="214" rx="46" ry="5" fill="#fde68a" opacity="0.3" />
        <ellipse cx="852" cy="214" rx="68" ry="5" fill="#fde68a" opacity="0.25" />
      </svg>
    </div>
  );
}

export const WaitingLoungeArt = StationPromenadeArt;

/**
 * Chapter 4 Centerpiece:
 * Editorial themed vector artwork for the "Ask Fog Mode" Q&A Concierge section.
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
        x: 24,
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
        <polygon points="0,178 86,84 176,178" fill="var(--art-mtn-1)" />
        <polygon points="150,178 252,66 360,178" fill="var(--art-mtn-2)" />

        <g transform="translate(180, 96)">
          <circle className="qa-radar-ring" cx="0" cy="0" r="38" fill="none" stroke="#f22c66" strokeWidth="2" opacity="0.65" />
          <circle className="qa-radar-ring" cx="0" cy="0" r="38" fill="none" stroke="#8a96f5" strokeWidth="1.5" opacity="0.5" />
          <circle cx="0" cy="0" r="34" fill="#282d75" />
          <circle cx="0" cy="0" r="24" fill="none" stroke="#8a96f5" strokeWidth="1.4" strokeDasharray="4 4" />
          <circle cx="0" cy="0" r="7" fill="#f22c66" />
          <path d="M0,-20 L5,-4 L0,-8 L-5,-4 Z" fill="#fde68a" />
          <path d="M0,20 L5,4 L0,8 L-5,4 Z" fill="#c7d2fe" />
        </g>

        <g className="qa-bubble">
          <rect x="26" y="30" width="118" height="36" rx="12" fill="#ffffff" stroke="#e3dff5" strokeWidth="1.5" />
          <rect x="40" y="42" width="66" height="5" rx="2.5" fill="#282d75" opacity="0.78" />
          <rect x="40" y="52" width="44" height="4.5" rx="2.2" fill="#9ea4cc" />
          <circle cx="124" cy="48" r="8" fill="#ffe4ec" />
          <text x="124" y="51.5" textAnchor="middle" fontSize="10" fontWeight="800" fill="#f22c66" fontFamily="Plus Jakarta Sans, sans-serif">
            ?
          </text>
        </g>

        <g className="qa-bubble">
          <rect x="218" y="44" width="118" height="42" rx="12" fill="#282d75" />
          <circle cx="236" cy="60" r="6" fill="#4ade80" />
          <rect x="248" y="55" width="74" height="5" rx="2.5" fill="#ffffff" />
          <rect x="248" y="66" width="54" height="4.5" rx="2.2" fill="#c7d2fe" />
          <rect x="230" y="75" width="90" height="3" rx="1.5" fill="#f22c66" />
        </g>

        <g className="qa-mini-train">
          <path d="M110,174 C112,164 126,158 148,158 L226,158 L226,175 L110,175 Z" fill="#282d75" />
          <path d="M126,164 L226,164 L226,170 L122,170 Z" fill="#ffffff" />
          <rect x="126" y="170" width="100" height="2" fill="#f22c66" />
          {[142, 158, 174, 190, 206].map((wx) => (
            <rect key={wx} x={wx} y="165" width="10" height="4" rx="1" fill="#fde68a" />
          ))}
        </g>

        <path
          d="M0,176 H360 V220 H342 V202 A24,24 0 0,0 294,202 V220 H268 V202 A24,24 0 0,0 220,202 V220 H194 V202 A24,24 0 0,0 146,202 V220 H120 V202 A24,24 0 0,0 72,202 V220 H46 V202 A24,24 0 0,0 0,202 Z"
          fill="#23296e"
        />
        <rect x="0" y="175" width="360" height="2.5" fill="#f22c66" />
      </svg>
    </div>
  );
}
