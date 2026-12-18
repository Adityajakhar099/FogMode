import React, { useEffect, useRef } from "react";
import gsap from "gsap";

/**
 * Theme-matched railway loading overlay (lavender-white, royal indigo viaduct,
 * blush rising sun, rose-magenta glowing track, and GSAP-animated express train).
 */
export default function ThemeLoader({ visible, label = "Preparing Fog Mode...", sublabel = "Syncing live trains & winter fog intelligence" }) {
  const rootRef = useRef(null);

  useEffect(() => {
    if (!visible || !rootRef.current) return;
    if (typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) {
      return;
    }
    const ctx = gsap.context(() => {
      gsap.fromTo(
        ".fm-loader-card",
        { y: 14, opacity: 0, scale: 0.96 },
        { y: 0, opacity: 1, scale: 1, duration: 0.36, ease: "power3.out" }
      );
      gsap.fromTo(
        ".fm-loader-train",
        { x: -120 },
        { x: 250, duration: 1.55, ease: "power1.inOut", repeat: -1 }
      );
      gsap.to(".fm-loader-sun", {
        scale: 1.09,
        transformOrigin: "center center",
        duration: 1.4,
        yoyo: true,
        repeat: -1,
        ease: "sine.inOut"
      });
      gsap.fromTo(
        ".fm-loader-bar-fill",
        { xPercent: -100 },
        { xPercent: 220, duration: 1.35, ease: "power2.inOut", repeat: -1 }
      );
    }, rootRef);
    return () => ctx.revert();
  }, [visible]);

  if (!visible) return null;

  return (
    <div className="fm-loader-overlay" ref={rootRef} role="progressbar" aria-label={label} aria-busy="true">
      <div className="fm-loader-card">
        <div className="fm-loader-brand">FogMode</div>
        <svg className="fm-loader-svg" viewBox="0 0 260 88" aria-hidden="true">
          <defs>
            <linearGradient id="fmLdrSun" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor="#f99eb9" />
              <stop offset="100%" stopColor="#fbd0df" />
            </linearGradient>
            <clipPath id="fmLdrClip">
              <rect x="10" y="6" width="240" height="72" rx="12" />
            </clipPath>
          </defs>
          <g clipPath="url(#fmLdrClip)">
            <rect x="10" y="6" width="240" height="72" rx="12" fill="#f7f5fd" />
            <circle className="fm-loader-sun" cx="192" cy="46" r="24" fill="url(#fmLdrSun)" />
            <polygon points="10,60 56,22 104,60" fill="#d4dafc" />
            <polygon points="78,60 128,30 180,60" fill="#b7c2f7" />
            <polygon points="168,60 214,24 254,60" fill="#d4dafc" />

            {/* Gliding express train */}
            <g className="fm-loader-train">
              <path d="M0,55 C2,48 12,44 26,43 L92,43 L92,57 L0,57 Z" fill="#282d75" />
              <path d="M12,48 L92,48 L92,53 L10,53 Z" fill="#ffffff" />
              <rect x="12" y="53" width="80" height="1.8" fill="#f22c66" />
              {[24, 38, 52, 66, 80].map((wx) => (
                <rect key={wx} x={wx} y="49" width="9" height="3.2" rx="1" fill="#2d3486" />
              ))}
            </g>

            {/* Arched viaduct deck */}
            <path
              d="M10,57 H250 V78 H234 V72 A14,14 0 0,0 206,72 V78 H192 V72 A14,14 0 0,0 164,72 V78 H150 V72 A14,14 0 0,0 122,72 V78 H108 V72 A14,14 0 0,0 80,72 V78 H66 V72 A14,14 0 0,0 38,72 V78 H10 Z"
              fill="#282d75"
            />
            <rect x="10" y="56" width="240" height="2.2" fill="#f22c66" opacity="0.85" />
          </g>
        </svg>

        <div className="fm-loader-bar">
          <div className="fm-loader-bar-fill" />
        </div>
        <div className="fm-loader-label">{label}</div>
        <div className="fm-loader-sub">{sublabel}</div>
      </div>
    </div>
  );
}
