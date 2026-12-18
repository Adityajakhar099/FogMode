import React, { useEffect, useRef } from "react";
import gsap from "gsap";

/**
 * Chapter 2 Centerpiece:
 * Interactive "Backup Departure Platforms" scene — shows suggested onward trains
 * parked on parallel junction platforms waiting to be selected, animated with GSAP.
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
      // Smooth staggered platform arrival entrance
      gsap.fromTo(
        ".bp-train-unit",
        { x: -38, opacity: 0.2 },
        {
          x: 0,
          opacity: 1,
          duration: 0.9,
          stagger: 0.16,
          ease: "power3.out"
        }
      );

      // Gentle ambient engine idle breathe
      gsap.to(".bp-train-body", {
        y: -1.4,
        duration: 1.9,
        stagger: 0.35,
        repeat: -1,
        yoyo: true,
        ease: "sine.inOut"
      });

      // Blinking railway platform signal indicators
      gsap.to(".bp-sig-pulse", {
        opacity: 0.35,
        duration: 1.1,
        stagger: 0.3,
        repeat: -1,
        yoyo: true,
        ease: "sine.inOut"
      });

      // Soft drifting winter fog wisps
      gsap.to(".bp-fog-wisp", {
        x: 28,
        duration: 6.5,
        stagger: 1.2,
        repeat: -1,
        yoyo: true,
        ease: "sine.inOut"
      });
    }, ref);
    return () => ctx.revert();
  }, [visibleTrains.length]);

  // Animate selected train subtly gliding forward & lighting its headlight beam
  useEffect(() => {
    if (!ref.current) return;
    if (typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) {
      return;
    }
    const ctx = gsap.context(() => {
      visibleTrains.forEach((_, idx) => {
        const isSel = idx === selectedIdx;
        gsap.to(`.bp-train-slot-${idx}`, {
          x: isSel ? 12 : 0,
          duration: 0.45,
          ease: "power2.out"
        });
        gsap.to(`.bp-beam-${idx}`, {
          opacity: isSel ? 0.52 : 0.12,
          duration: 0.35,
          ease: "power2.out"
        });
      });
    }, ref);
    return () => ctx.revert();
  }, [selectedIdx, visibleTrains.length]);

  const slotConfigs = [
    { x: 46, y: 120, pf: "PF 1", accent: "#f22c66" },
    { x: 348, y: 132, pf: "PF 2", accent: "#6366f1" },
    { x: 650, y: 120, pf: "PF 3", accent: "#10b981" }
  ];

  return (
    <div className="art-pano-wrap" ref={ref}>
      <svg
        className="art-pano-svg"
        viewBox="0 0 960 250"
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
            <stop offset="0%" stopColor="#fde68a" stopOpacity="0.88" />
            <stop offset="100%" stopColor="#fde68a" stopOpacity="0" />
          </linearGradient>
        </defs>

        {/* Sky & Backdrop */}
        <rect width="960" height="250" rx="18" fill="url(#bpSky)" />
        <circle cx="810" cy="72" r="46" fill="url(#bpSun)" opacity="0.62" />

        {/* Faceted Mountains */}
        <polygon points="0,192 98,96 204,192" fill="var(--art-mtn-1)" />
        <polygon points="150,192 284,78 418,192" fill="var(--art-mtn-2)" />
        <polygon points="368,192 508,92 648,192" fill="var(--art-mtn-1)" />
        <polygon points="580,192 730,74 875,192" fill="var(--art-mtn-2)" />
        <polygon points="810,192 910,112 960,192" fill="var(--art-mtn-1)" />

        {/* Drifting Winter Fog Ribbons */}
        <rect className="bp-fog-wisp" x="40" y="66" width="160" height="10" rx="5" fill="#ffffff" opacity="0.42" />
        <rect className="bp-fog-wisp" x="410" y="54" width="190" height="9" rx="4.5" fill="#ffffff" opacity="0.34" />
        <rect className="bp-fog-wisp" x="700" y="88" width="140" height="8" rx="4" fill="#ffffff" opacity="0.36" />

        {/* Overhead Junction Canopy Architecture */}
        <path d="M24,42 L936,42 L916,58 L44,58 Z" fill="#23296e" />
        <rect x="44" y="56" width="872" height="3" fill="#f22c66" />
        {/* Canopy Support Pillars */}
        {[175, 480, 785].map((px) => (
          <g key={px}>
            <rect x={px - 4} y="58" width="8" height="142" fill="#2d3486" opacity="0.55" />
            <circle cx={px} cy="72" r="6" fill="#fde68a" opacity="0.82" />
          </g>
        ))}

        {/* Central Junction Signboard */}
        <g transform="translate(342, 18)">
          <rect x="0" y="0" width="276" height="28" rx="14" fill="#282d75" stroke="#f22c66" strokeWidth="1.8" />
          <text
            x="138"
            y="18"
            textAnchor="middle"
            fontSize="10.5"
            fontWeight="800"
            letterSpacing="1.1"
            fill="#ffffff"
            fontFamily="Plus Jakarta Sans, sans-serif"
          >
            {stationCode} JUNCTION · BACKUP PLATFORMS
          </text>
        </g>

        {/* Overhead Catenary Wires */}
        <line x1="0" y1="104" x2="960" y2="104" stroke="#6366f1" strokeWidth="1" opacity="0.38" />
        <line x1="0" y1="112" x2="960" y2="112" stroke="#6366f1" strokeWidth="0.8" opacity="0.28" />

        {/* Platform Concrete Deck & Parallel Rail Bed */}
        <rect x="0" y="186" width="960" height="64" fill="#23296e" />
        <rect x="0" y="184" width="960" height="4" fill="#f22c66" />
        {/* Yellow tactile platform safety stripe */}
        <line x1="20" y1="196" x2="940" y2="196" stroke="#fde68a" strokeWidth="2.5" strokeDasharray="16 10" opacity="0.72" />
        {/* Stylized viaduct arches at bottom edge */}
        <path
          d="M0,214 H960 V250 H920 V236 A28,28 0 0,0 864,236 V250 H792 V236 A28,28 0 0,0 736,236 V250 H664 V236 A28,28 0 0,0 608,236 V250 H536 V236 A28,28 0 0,0 480,236 V250 H408 V236 A28,28 0 0,0 352,236 V250 H280 V236 A28,28 0 0,0 224,236 V250 H152 V236 A28,28 0 0,0 96,236 V250 H24 V236 A28,28 0 0,0 0,236 Z"
          fill="#1a1f58"
        />

        {/* Waiting Backup Trains on Platforms (Clickable to Select!) */}
        {visibleTrains.length > 0 ? (
          visibleTrains.map((opt, idx) => {
            const cfg = slotConfigs[idx] || slotConfigs[0];
            const isSel = idx === selectedIdx;
            return (
              <g
                key={`${opt.train}-${idx}`}
                className={`bp-train-unit bp-train-slot-${idx}`}
                transform={`translate(${cfg.x}, ${cfg.y})`}
                onClick={() => onSelect?.(idx)}
                style={{ cursor: "pointer" }}
              >
                {/* Overhead Platform Departure Sign */}
                <g transform="translate(52, -46)">
                  <rect
                    x="0"
                    y="0"
                    width="148"
                    height="30"
                    rx="9"
                    fill={isSel ? "#f22c66" : "#282d75"}
                    stroke={isSel ? "#fde68a" : "#8a96f5"}
                    strokeWidth={isSel ? "2" : "1.2"}
                  />
                  <text
                    x="12"
                    y="19"
                    fontSize="9.5"
                    fontWeight="800"
                    fill="#fde68a"
                    fontFamily="Plus Jakarta Sans, sans-serif"
                  >
                    {cfg.pf}
                  </text>
                  <text
                    x="46"
                    y="19"
                    fontSize="10.5"
                    fontWeight="800"
                    fill="#ffffff"
                    fontFamily="Plus Jakarta Sans, sans-serif"
                  >
                    {opt.depLabel} · #{opt.train}
                  </text>
                </g>

                {/* Signal Post beside each train */}
                <g transform="translate(242, 4)">
                  <rect x="0" y="0" width="4" height="58" fill="#1e235c" />
                  <rect x="-5" y="-2" width="14" height="26" rx="6" fill="#181d4d" stroke="#4f5ba8" strokeWidth="1" />
                  <circle
                    className="bp-sig-pulse"
                    cx="2"
                    cy="6"
                    r="3.8"
                    fill={isSel ? "#4ade80" : "#fbbf24"}
                  />
                  <circle cx="2" cy="17" r="3" fill={isSel ? "#166534" : "#f22c66"} opacity="0.55" />
                </g>

                {/* Volumetric Headlight Cone (brightens when selected!) */}
                <polygon
                  className={`bp-beam-${idx}`}
                  points="232,42 292,22 292,62"
                  fill="url(#bpHeadlight)"
                  opacity={isSel ? 0.52 : 0.12}
                />

                {/* Express Train Body */}
                <g className="bp-train-body">
                  {/* Selection glow halo */}
                  {isSel && (
                    <rect
                      x="-5"
                      y="10"
                      width="246"
                      height="52"
                      rx="14"
                      fill="none"
                      stroke="#f22c66"
                      strokeWidth="2.4"
                      opacity="0.72"
                    />
                  )}
                  {/* Aerodynamic Shell */}
                  <path
                    d="M4,18 C4,14 8,12 14,12 L202,12 C219,12 232,26 236,42 L236,56 L4,56 Z"
                    fill={isSel ? "#282d75" : "#3a439e"}
                  />
                  {/* White Express Stripe */}
                  <path
                    d="M4,27 L224,27 L232,41 L4,41 Z"
                    fill="#ffffff"
                    opacity="0.96"
                  />
                  {/* Rose Magenta Speed Line */}
                  <rect x="4" y="41" width="230" height="4" fill={isSel ? "#f22c66" : cfg.accent} />
                  {/* Glowing Passenger Windows */}
                  {[18, 44, 70, 96, 122, 148, 174].map((wx) => (
                    <rect
                      key={wx}
                      x={wx}
                      y="29.5"
                      width="19"
                      height="9"
                      rx="2.5"
                      fill={isSel ? "#fde68a" : "#dbeafe"}
                    />
                  ))}
                  {/* Cab Windshield */}
                  <path d="M200,29 L221,29 L228,39 L200,39 Z" fill="#1e235c" />
                  {/* Headlight Lamp */}
                  <circle cx="231" cy="48" r="3.5" fill="#fde68a" />
                  {/* Bogies & Wheels */}
                  {[36, 62, 166, 192].map((cx) => (
                    <circle key={cx} cx={cx} cy="58" r="5.5" fill="#181d4d" stroke="#8a96f5" strokeWidth="1.5" />
                  ))}
                </g>

                {/* Ready Badge under Selected Train */}
                {isSel && (
                  <g transform="translate(56, 70)">
                    <rect x="0" y="0" width="128" height="20" rx="10" fill="#4ade80" />
                    <text
                      x="64"
                      y="13.5"
                      textAnchor="middle"
                      fontSize="9"
                      fontWeight="800"
                      fill="#0f2f1f"
                      fontFamily="Plus Jakarta Sans, sans-serif"
                    >
                      SELECTED · READY
                    </text>
                  </g>
                )}
              </g>
            );
          })
        ) : (
          <text
            x="480"
            y="148"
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
 * with GSAP-animated passengers walking with luggage from the platform to the resting area.
 */
export function StationPromenadeArt({ stationCode = "CNB" }) {
  const ref = useRef(null);

  useEffect(() => {
    if (!ref.current) return;
    if (typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) {
      return;
    }
    const ctx = gsap.context(() => {
      // Smooth continuous passenger flow walking from platform exit -> hotel & café
      const walkers = [
        { cls: ".sp-walker-1", startX: 210, endX: 605, dur: 9.5, delay: 0 },
        { cls: ".sp-walker-2", startX: 230, endX: 645, dur: 11.2, delay: 2.8 },
        { cls: ".sp-walker-3", startX: 205, endX: 590, dur: 10.4, delay: 5.6 }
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
              "88%": { opacity: 1 },
              "100%": { opacity: 0 }
            }
          }
        );
      });

      // Gentle walking bounce for passengers
      gsap.to(".sp-walker-bob", {
        y: -2.6,
        duration: 0.42,
        stagger: 0.14,
        repeat: -1,
        yoyo: true,
        ease: "sine.inOut"
      });

      // Café coffee steam rising
      gsap.to(".sp-steam", {
        y: -9,
        opacity: 0.15,
        duration: 2.2,
        stagger: 0.45,
        repeat: -1,
        yoyo: true,
        ease: "sine.inOut"
      });

      // Soft pulsing warm hotel room glow & blush sun
      gsap.to(".sp-sun-halo", {
        scale: 1.07,
        transformOrigin: "center center",
        duration: 3.1,
        repeat: -1,
        yoyo: true,
        ease: "sine.inOut"
      });

      gsap.to(".sp-cloud", {
        x: 22,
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

        {/* Gradient Sky */}
        <rect width="960" height="250" rx="18" fill="url(#spSky)" />

        {/* Blush Sun Halo */}
        <circle className="sp-sun-halo" cx="485" cy="74" r="46" fill="url(#spSun)" opacity="0.65" />
        <circle cx="485" cy="74" r="30" fill="#ffc6d8" opacity="0.55" />

        {/* Soft Clouds */}
        <rect className="sp-cloud" x="150" y="34" width="110" height="10" rx="5" fill="#ffffff" opacity="0.52" />
        <rect className="sp-cloud" x="595" y="28" width="96" height="9" rx="4.5" fill="#ffffff" opacity="0.45" />

        {/* Faceted Mountains */}
        <polygon points="0,196 115,98 240,196" fill="var(--art-mtn-1)" />
        <polygon points="185,196 340,78 492,196" fill="var(--art-mtn-2)" />
        <polygon points="435,196 588,92 735,196" fill="var(--art-mtn-1)" />
        <polygon points="670,196 825,84 960,196" fill="var(--art-mtn-2)" />

        {/* LEFT: STATION PLATFORM CANOPY & ARRIVED TRAIN */}
        <g>
          {/* Canopy Roof */}
          <path d="M12,92 L248,92 L238,106 L22,106 Z" fill="#23296e" />
          <rect x="22" y="104" width="216" height="3" fill="#f22c66" />
          <rect x="44" y="106" width="7" height="90" fill="#2d3486" />
          <rect x="206" y="106" width="7" height="90" fill="#2d3486" />

          {/* Platform Sign */}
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

          {/* Exit Archway Pillar */}
          <path d="M190,196 V142 A22,22 0 0,1 234,142 V196 Z" fill="#3a439e" opacity="0.28" />
        </g>

        {/* CENTER: LIT STATION-TO-LOUNGE PROMENADE WALKWAY */}
        <g>
          {/* Glowing Promenade Lampposts */}
          {[312, 434, 554].map((lx) => (
            <g key={lx}>
              <rect x={lx - 2} y="124" width="4" height="72" fill="#282d75" />
              <circle cx={lx} cy="122" r="7" fill="#fde68a" />
              <ellipse cx={lx} cy="122" rx="16" ry="12" fill="#fde68a" opacity="0.22" />
            </g>
          ))}

          {/* Directional Signpost in Center */}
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

          {/* Animated Traveler 1: Rolling Suitcase Passenger */}
          <g className="sp-walker-1" transform="translate(210, 158)">
            <g className="sp-walker-bob">
              {/* Rolling suitcase behind traveler */}
              <rect x="-15" y="18" width="12" height="16" rx="3" fill="#f22c66" />
              <line x1="-7" y1="18" x2="2" y2="12" stroke="#282d75" strokeWidth="1.8" />
              <circle cx="-12" cy="36" r="2.2" fill="#181d4d" />
              <circle cx="-5" cy="36" r="2.2" fill="#181d4d" />
              {/* Person */}
              <circle cx="8" cy="4" r="5" fill="#282d75" />
              <path d="M3,11 Q8,9 13,11 L15,24 L1,24 Z" fill="#3a439e" />
              <line x1="5" y1="24" x2="2" y2="36" stroke="#282d75" strokeWidth="2.8" strokeLinecap="round" />
              <line x1="11" y1="24" x2="15" y2="36" stroke="#282d75" strokeWidth="2.8" strokeLinecap="round" />
            </g>
          </g>

          {/* Animated Traveler 2: Backpacker + Coffee */}
          <g className="sp-walker-2" transform="translate(230, 160)">
            <g className="sp-walker-bob">
              <rect x="-5" y="10" width="7" height="12" rx="3" fill="#f99eb9" />
              <circle cx="7" cy="4" r="4.8" fill="#282d75" />
              <path d="M2,11 Q7,9 12,11 L13,23 L1,23 Z" fill="#f22c66" />
              <line x1="4" y1="23" x2="1" y2="34" stroke="#282d75" strokeWidth="2.6" strokeLinecap="round" />
              <line x1="10" y1="23" x2="14" y2="34" stroke="#282d75" strokeWidth="2.6" strokeLinecap="round" />
            </g>
          </g>

          {/* Animated Traveler 3: Family Duo */}
          <g className="sp-walker-3" transform="translate(205, 159)">
            <g className="sp-walker-bob">
              <rect x="-14" y="19" width="11" height="14" rx="2.5" fill="#6366f1" />
              <circle cx="6" cy="4" r="4.8" fill="#282d75" />
              <path d="M1,11 Q6,9 11,11 L12,24 L0,24 Z" fill="#282d75" />
              <line x1="4" y1="24" x2="1" y2="35" stroke="#282d75" strokeWidth="2.6" strokeLinecap="round" />
              <line x1="9" y1="24" x2="13" y2="35" stroke="#282d75" strokeWidth="2.6" strokeLinecap="round" />
              {/* Companion */}
              <circle cx="22" cy="8" r="4" fill="#282d75" />
              <path d="M18,14 Q22,12 26,14 L27,25 L17,25 Z" fill="#f22c66" />
              <line x1="20" y1="25" x2="18" y2="35" stroke="#282d75" strokeWidth="2.2" strokeLinecap="round" />
              <line x1="24" y1="25" x2="27" y2="35" stroke="#282d75" strokeWidth="2.2" strokeLinecap="round" />
            </g>
          </g>
        </g>

        {/* RIGHT: BOUTIQUE HOTEL, RETIRING ROOMS & STATION CAFÉ */}
        <g transform="translate(612, 0)">
          {/* Hotel Tower */}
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
          {/* Glowing Hotel Room Windows */}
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
          {/* Warm Arched Lobby Entrance */}
          <path d="M56,196 V164 A16,16 0 0,1 88,164 V196 Z" fill="#fde68a" />

          {/* Station Café & Restaurant Pavilion */}
          <g transform="translate(158, 108)">
            <rect x="0" y="14" width="166" height="74" rx="10" fill="#3a439e" />
            {/* Striped Rose & White Café Awning */}
            <path d="M-6,14 L172,14 L166,30 L0,30 Z" fill="#f22c66" />
            {[12, 40, 68, 96, 124, 150].map((sx) => (
              <rect key={sx} x={sx} y="14" width="13" height="16" fill="#ffffff" opacity="0.92" />
            ))}
            {/* Warm Café Dining Windows */}
            <rect x="14" y="40" width="60" height="34" rx="6" fill="#fef3c7" opacity="0.95" />
            <rect x="88" y="40" width="64" height="34" rx="6" fill="#fef3c7" opacity="0.95" />
            {/* Floating Hot Tea / Coffee Emblem */}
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
        {/* Warm Lamp & Entrance Reflections on Promenade */}
        <ellipse cx="312" cy="212" rx="34" ry="4" fill="#fde68a" opacity="0.26" />
        <ellipse cx="434" cy="212" rx="34" ry="4" fill="#fde68a" opacity="0.26" />
        <ellipse cx="554" cy="212" rx="34" ry="4" fill="#fde68a" opacity="0.26" />
        <ellipse cx="684" cy="214" rx="46" ry="5" fill="#fde68a" opacity="0.3" />
        <ellipse cx="852" cy="214" rx="68" ry="5" fill="#fde68a" opacity="0.25" />
      </svg>
    </div>
  );
}

// Backwards-compatible alias
export const WaitingLoungeArt = StationPromenadeArt;

/**
 * Chapter 4 Centerpiece:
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
