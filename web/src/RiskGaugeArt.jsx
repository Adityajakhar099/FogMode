import React, { useEffect, useRef } from "react";
import gsap from "gsap";

const STATE_RING_COLORS = {
  SAFE: { stroke: "#22c55e", glow: "rgba(34, 197, 94, 0.35)", pillBg: "rgba(34, 197, 94, 0.16)", pillText: "#16a34a" },
  WATCH: { stroke: "#f59e0b", glow: "rgba(245, 158, 11, 0.38)", pillBg: "rgba(245, 158, 11, 0.18)", pillText: "#d97706" },
  AT_RISK: { stroke: "#f97316", glow: "rgba(249, 115, 22, 0.42)", pillBg: "rgba(249, 115, 22, 0.18)", pillText: "#ea580c" },
  CRITICAL: { stroke: "#f22c66", glow: "rgba(242, 44, 102, 0.48)", pillBg: "rgba(242, 44, 102, 0.18)", pillText: "#f22c66" },
  DISRUPTED: { stroke: "#ef4444", glow: "rgba(239, 68, 68, 0.5)", pillBg: "rgba(239, 68, 68, 0.2)", pillText: "#ef4444" },
  UNKNOWN: { stroke: "#8a96f5", glow: "rgba(138, 150, 245, 0.35)", pillBg: "rgba(138, 150, 245, 0.18)", pillText: "#6366f1" }
};

/**
 * Animated radial SVG Risk Gauge + subtle mini viaduct horizon silhouette,
 * echoing the landing hero's editorial indigo/rose aesthetic inside the live dashboard.
 */
export function RiskRingGauge({ state = "UNKNOWN", score = null, isDisrupted = false }) {
  const ringRef = useRef(null);
  const pct = !isDisrupted && score !== null && score !== undefined ? Math.max(0, Math.min(100, Math.round(Number(score) * 100))) : null;
  const radius = 34;
  const circumference = 2 * Math.PI * radius;
  const fillRatio = isDisrupted ? 1 : pct !== null ? Math.max(0.06, pct / 100) : 0.12;
  const targetOffset = circumference * (1 - fillRatio);
  const palette = STATE_RING_COLORS[state] || STATE_RING_COLORS.UNKNOWN;

  useEffect(() => {
    const circle = ringRef.current;
    if (!circle) return;
    const reduced =
      typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    gsap.killTweensOf(circle);
    gsap.to(circle, {
      strokeDashoffset: targetOffset,
      duration: reduced ? 0 : 0.85,
      ease: "power3.out"
    });
  }, [targetOffset, state]);

  return (
    <div className="dash-gauge-wrap" style={{ "--gauge-glow": palette.glow }}>
      <svg className="dash-gauge-svg" viewBox="0 0 84 84" aria-hidden="true">
        <circle className="dash-gauge-track" cx="42" cy="42" r={radius} strokeWidth="6.5" fill="none" />
        <circle
          ref={ringRef}
          className="dash-gauge-progress"
          cx="42"
          cy="42"
          r={radius}
          strokeWidth="6.5"
          stroke={palette.stroke}
          strokeLinecap="round"
          fill="none"
          strokeDasharray={circumference}
          strokeDashoffset={targetOffset}
          transform="rotate(-90 42 42)"
        />
      </svg>
      <div className="dash-gauge-center">
        <span className="risk-pct dash-gauge-val" style={{ fontSize: isDisrupted ? "0.72rem" : "1.32rem", margin: 0 }}>
          {isDisrupted ? "DISRUPTED" : pct !== null ? `${pct}%` : "N/A"}
        </span>
        {!isDisrupted && <span className="dash-gauge-sub">RISK</span>}
      </div>
    </div>
  );
}

/**
 * Subtle decorative mini viaduct & mountain horizon art tucked behind the top risk card
 * to unify the dashboard visually with the main landing page theme.
 */
export function MiniViaductBackdrop() {
  return (
    <svg
      className="dash-viaduct-bg"
      viewBox="0 0 420 52"
      preserveAspectRatio="xMidYMax slice"
      aria-hidden="true"
    >
      <circle cx="366" cy="28" r="22" fill="#f99eb9" opacity="0.16" />
      <polygon points="0,52 64,22 132,52" fill="currentColor" opacity="0.045" />
      <polygon points="94,52 178,16 262,52" fill="currentColor" opacity="0.06" />
      <polygon points="228,52 308,24 388,52" fill="currentColor" opacity="0.05" />
    </svg>
  );
}
