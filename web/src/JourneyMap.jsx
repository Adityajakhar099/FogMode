import React, { useEffect, useMemo, useRef, useState } from "react";
import L from "leaflet";
import "leaflet/dist/leaflet.css";
import { Compass, Layers, LocateFixed, Train } from "lucide-react";
import { escapeHtml, fmtClock } from "./helpers";

const DEMO_CORRIDOR_ORDER = ["NDLS", "GZB", "ALJN", "TDL", "ETW", "CNB", "LKO", "PRYJ", "BSB", "DDU", "PNBE"];

function interpolateAlongPath(points, frac) {
  if (!points || points.length === 0) return null;
  if (points.length === 1) return points[0];
  const f = Math.max(0, Math.min(1, frac));
  const segs = [];
  let total = 0;
  for (let i = 0; i < points.length - 1; i++) {
    const dLat = points[i + 1][0] - points[i][0];
    const dLon = points[i + 1][1] - points[i][1];
    const dist = Math.hypot(dLat, dLon);
    segs.push(dist);
    total += dist;
  }
  if (total === 0) return points[0];
  let target = f * total;
  for (let i = 0; i < segs.length; i++) {
    if (target <= segs[i] || i === segs.length - 1) {
      const t = segs[i] > 0 ? target / segs[i] : 0;
      return [
        points[i][0] + (points[i + 1][0] - points[i][0]) * t,
        points[i][1] + (points[i + 1][1] - points[i][1]) * t
      ];
    }
    target -= segs[i];
  }
  return points[points.length - 1];
}

function buildFallbackStops(fromCode, toCode, stationsMap, useDemoCorridor = false) {
  const from = String(fromCode || "").toUpperCase();
  const to = String(toCode || "").toUpperCase();
  let codes = [];
  if (useDemoCorridor) {
    const iA = DEMO_CORRIDOR_ORDER.indexOf(from);
    const iB = DEMO_CORRIDOR_ORDER.indexOf(to);
    if (iA >= 0 && iB >= 0) {
      const step = iB >= iA ? 1 : -1;
      for (let i = iA; step > 0 ? i <= iB : i >= iB; i += step) {
        codes.push(DEMO_CORRIDOR_ORDER[i]);
      }
    } else {
      codes = [from, to].filter(Boolean);
    }
  } else {
    codes = [from, to].filter(Boolean);
  }
  return codes
    .map((c) => {
      const s = stationsMap?.[c];
      if (!s || s.lat == null || s.lon == null) return null;
      return { code: c, name: s.name || c, lat: Number(s.lat), lon: Number(s.lon) };
    })
    .filter(Boolean);
}

function makePulseIcon(color, label) {
  return L.divIcon({
    className: "fm-train-marker-wrap",
    html: `
      <div class="fm-pulse-pin" style="--pin-color:${escapeHtml(color)}">
        <span class="fm-pulse-ring"></span>
        <span class="fm-pulse-core">🚆</span>
        <span class="fm-pulse-tag">${escapeHtml(label)}</span>
      </div>
    `,
    iconSize: [32, 32],
    iconAnchor: [16, 16]
  });
}

function makeLandmarkIcon(bg, border, text) {
  return L.divIcon({
    className: "fm-landmark-wrap",
    html: `<div class="fm-landmark" style="background:${escapeHtml(bg)};border-color:${escapeHtml(border)}">${escapeHtml(text)}</div>`,
    iconSize: [28, 28],
    iconAnchor: [14, 14]
  });
}

function fmtMinOfDay(mins) {
  const m = ((Math.round(mins) % 1440) + 1440) % 1440;
  return `${String(Math.floor(m / 60)).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`;
}

export default function JourneyMap({ trip, stations, options = [], hotels = [], isSim, focusTarget, focusSeq }) {
  const containerRef = useRef(null);
  const mapRef = useRef(null);
  const layersRef = useRef(null);
  const railTileRef = useRef(null);
  const [showRailOverlay, setShowRailOverlay] = useState(true);

  const weatherByCode = useMemo(() => {
    const m = {};
    for (const seg of [...(trip?.weather?.segments || []), ...(trip?.weatherLeg2?.segments || [])]) {
      if (seg?.station) m[String(seg.station).toUpperCase()] = seg;
    }
    return m;
  }, [trip]);

  // Compute routes, real-time dual-train motion, and exact interchange outcome (Caught / Missed / Who reached first)
  const geo = useMemo(() => {
    const leg1 = trip?.leg1 || {};
    const leg2 = trip?.leg2 || {};
    const transfer = String(trip?.transferStn || (isSim ? "CNB" : "")).toUpperCase();
    const dest = String(trip?.destStn || (isSim ? "PRYJ" : "")).toUpperCase();
    const board = String(leg1.boardingStn || leg1.origin || (isSim ? "NDLS" : "")).toUpperCase();

    const stops1 =
      leg1.mapStops?.length >= 2
        ? leg1.mapStops.map((s) => ({ ...s, lat: Number(s.lat), lon: Number(s.lon) }))
        : buildFallbackStops(board, transfer, stations, Boolean(isSim));

    const stops2 =
      leg2.mapStops?.length >= 2
        ? leg2.mapStops.map((s) => ({ ...s, lat: Number(s.lat), lon: Number(s.lon) }))
        : buildFallbackStops(transfer, dest, stations, Boolean(isSim));

    const path1 =
      leg1.mapPath?.length >= 2
        ? leg1.mapPath.map(([la, lo]) => [Number(la), Number(lo)])
        : stops1.map((s) => [s.lat, s.lon]);

    const path2 =
      leg2.mapPath?.length >= 2
        ? leg2.mapPath.map(([la, lo]) => [Number(la), Number(lo)])
        : stops2.map((s) => [s.lat, s.lon]);

    // Train 2 inbound approach track (so Train 2 visibly moves TOWARD the interchange before departing!)
    let inboundPath2 = [];
    if (leg2.inboundPath?.length >= 2) {
      inboundPath2 = leg2.inboundPath.map(([la, lo]) => [Number(la), Number(lo)]);
    } else if (isSim && stations?.LKO && stations?.[transfer] && transfer !== "LKO") {
      // In demo mode, Train 2 approaches CNB from Lucknow (northeast branch) so both trains converge cleanly!
      inboundPath2 = [
        [Number(stations.LKO.lat), Number(stations.LKO.lon)],
        [Number(stations[transfer].lat), Number(stations[transfer].lon)]
      ];
    }

    const interStop =
      stops1.find((s) => s.code === transfer) ||
      stops2.find((s) => s.code === transfer) ||
      (stations?.[transfer]
        ? { code: transfer, name: stations[transfer].name, lat: Number(stations[transfer].lat), lon: Number(stations[transfer].lon) }
        : null);

    // ===== Dual-Train Live Timing & Connection Outcome Engine =====
    const gapMin = Number(trip?.gapMin || 45);
    const mctMin = Number(trip?.mctMin || 20);
    const delay1 = trip?.mu != null ? Math.max(0, Number(trip.mu)) : 0;
    const delay2 = trip?.muConn != null ? Math.max(0, Number(trip.muConn)) : 0;

    let pos1 = null;
    let pos2 = null;
    let t1Phase = "EN_ROUTE"; // EN_ROUTE | ARRIVED
    let t2Phase = "APPROACHING"; // APPROACHING | AT_INTERCHANGE | DEPARTED
    let outcome = {
      code: "EN_ROUTE",
      tone: "info",
      badge: "BOTH TRAINS MOVING",
      headline: `Both trains moving toward ${transfer}`,
      detail: "",
      firstArriver: "",
      t1Clock: "",
      t2Clock: ""
    };

    if (isSim) {
      const nowT = Number(trip?.simNowMin || 30);
      const arr1 = 240 + delay1; // 14:00 + feeder delay
      const walkReady = arr1 + mctMin; // when passenger finishes platform change
      const dep2 = 240 + gapMin + delay2; // 14:45 + connecting train delay
      const arr2 = dep2 - 12; // Train 2 arrives at interchange 12m before departure

      // Train 1 position along path1
      if (path1.length >= 2) {
        if (nowT < arr1) {
          pos1 = interpolateAlongPath(path1, Math.max(0.04, nowT / arr1));
          t1Phase = "EN_ROUTE";
        } else {
          pos1 = path1[path1.length - 1];
          t1Phase = "ARRIVED";
        }
      }

      // Train 2 position: approaches on inboundPath2 -> boards at interchange -> departs on path2!
      if (nowT < arr2) {
        t2Phase = "APPROACHING";
        if (inboundPath2.length >= 2) {
          pos2 = interpolateAlongPath(inboundPath2, Math.max(0.06, Math.min(0.96, nowT / arr2)));
        } else if (interStop) {
          pos2 = [interStop.lat, interStop.lon];
        }
      } else if (nowT < dep2) {
        t2Phase = "AT_INTERCHANGE";
        pos2 = interStop ? [interStop.lat, interStop.lon] : path2[0];
      } else {
        t2Phase = "DEPARTED";
        if (path2.length >= 2) {
          // Move smoothly along onward path2 (full leg takes ~90 sim min)
          const onwardFrac = Math.min(0.96, Math.max(0.08, (nowT - dep2) / 75));
          pos2 = interpolateAlongPath(path2, onwardFrac);
        } else if (interStop) {
          pos2 = [interStop.lat, interStop.lon];
        }
      }

      const firstArriver =
        arr1 < arr2
          ? `Train 1 arrives first (${fmtClock(arr1)} vs Train 2 at ${fmtClock(arr2)})`
          : `Train 2 arrives first (${fmtClock(arr2)} vs Train 1 ETA ${fmtClock(arr1)})`;

      const canCatch = walkReady <= dep2;
      const marginMin = Math.round(dep2 - walkReady);

      if (t2Phase === "DEPARTED" && !canCatch) {
        outcome = {
          code: "MISSED",
          tone: "danger",
          badge: "CONNECTION MISSED",
          headline: `Train 2 departed ${transfer} at ${fmtClock(dep2)} before you could board!`,
          detail:
            nowT < arr1
              ? `Train 1 is still en route (ETA ${fmtClock(arr1)}, platform ready ${fmtClock(walkReady)}) — missed by ${Math.abs(marginMin)} min.`
              : `Train 1 arrived at ${fmtClock(arr1)}; after ${Math.round(mctMin)}m platform walk (${fmtClock(walkReady)}), Train 2 had already left (${Math.abs(marginMin)}m short).`,
          firstArriver,
          t1Clock: t1Phase === "ARRIVED" ? `Arrived ${fmtClock(arr1)}` : `ETA ${fmtClock(arr1)}`,
          t2Clock: `Departed ${fmtClock(dep2)}`
        };
      } else if (canCatch && nowT >= walkReady) {
        const savedByLeg2 = delay2 >= 15 && delay1 > gapMin - mctMin;
        outcome = {
          code: "CAUGHT",
          tone: "safe",
          badge: savedByLeg2 ? "SAVED BY TRAIN 2 DELAY!" : "CONNECTION CAUGHT!",
          headline:
            t2Phase === "DEPARTED"
              ? `Boarded Train 2! Departed ${transfer} at ${fmtClock(dep2)} toward ${dest}.`
              : `You reached Train 2's platform at ${fmtClock(walkReady)} (${marginMin}m spare before ${fmtClock(dep2)} departure)!`,
          detail: savedByLeg2
            ? `Train 1 was +${Math.round(delay1)}m late, but Train 2's +${Math.round(delay2)}m delay saved your transfer.`
            : `Train 1 arrived ${fmtClock(arr1)} + ${Math.round(mctMin)}m transfer walk completed cleanly.`,
          firstArriver,
          t1Clock: `Arrived ${fmtClock(arr1)}`,
          t2Clock: t2Phase === "DEPARTED" ? `Departed ${fmtClock(dep2)}` : `Departs ${fmtClock(dep2)}`
        };
      } else if (t1Phase === "ARRIVED" && nowT < walkReady) {
        outcome = {
          code: "WALKING",
          tone: canCatch ? "safe" : "warn",
          badge: "TRAIN 1 ARRIVED FIRST — WALKING",
          headline: `Train 1 arrived at ${transfer} (${fmtClock(arr1)}). Walking to Train 2 platform...`,
          detail: canCatch
            ? `Ready at ${fmtClock(walkReady)} — ${marginMin}m spare before Train 2 departs at ${fmtClock(dep2)}.`
            : `Walk finishes at ${fmtClock(walkReady)}, which is ${Math.abs(marginMin)}m AFTER Train 2's ${fmtClock(dep2)} departure!`,
          firstArriver,
          t1Clock: `Arrived ${fmtClock(arr1)}`,
          t2Clock: t2Phase === "AT_INTERCHANGE" ? `Boarding · Dep ${fmtClock(dep2)}` : `Arrives ${fmtClock(arr2)} · Dep ${fmtClock(dep2)}`
        };
      } else if (t2Phase === "AT_INTERCHANGE" && t1Phase === "EN_ROUTE") {
        outcome = {
          code: "T2_WAITING",
          tone: canCatch ? "warn" : "danger",
          badge: "TRAIN 2 AT INTERCHANGE FIRST!",
          headline: `Train 2 is ALREADY at ${transfer} (Departs ${fmtClock(dep2)}) while Train 1 is still approaching!`,
          detail: canCatch
            ? `Train 1 ETA ${fmtClock(arr1)} — tight transfer (${marginMin}m spare).`
            : `Train 1 ETA ${fmtClock(arr1)} (+${Math.round(mctMin)}m walk = ${fmtClock(walkReady)}) — will miss ${fmtClock(dep2)} departure by ${Math.abs(marginMin)}m!`,
          firstArriver,
          t1Clock: `En route · ETA ${fmtClock(arr1)}`,
          t2Clock: `At ${transfer} · Dep ${fmtClock(dep2)}`
        };
      } else {
        outcome = {
          code: "EN_ROUTE",
          tone: canCatch ? "info" : "warn",
          badge: "BOTH TRAINS LIVE ON TRACK",
          headline: canCatch
            ? `Both trains approaching ${transfer} — connection currently achievable (+${marginMin}m spare).`
            : `Both trains approaching ${transfer} — Train 1 projected ${Math.abs(marginMin)}m too late!`,
          detail: `Projected Train 1 arrival ${fmtClock(arr1)} (+${Math.round(mctMin)}m walk = ${fmtClock(walkReady)}) vs Train 2 departure ${fmtClock(dep2)}.`,
          firstArriver,
          t1Clock: `En route · ETA ${fmtClock(arr1)}`,
          t2Clock: `Approaching · Dep ${fmtClock(dep2)}`
        };
      }
    } else {
      // Live RailRadar mode positions & projected outcome
      if (trip?.leg1LiveMeta?.current_lat != null && trip?.leg1LiveMeta?.current_lon != null) {
        pos1 = [Number(trip.leg1LiveMeta.current_lat), Number(trip.leg1LiveMeta.current_lon)];
      } else if (path1.length >= 2) {
        pos1 = interpolateAlongPath(path1, 0.55);
      }

      if (trip?.leg2LiveMeta?.current_lat != null && trip?.leg2LiveMeta?.current_lon != null) {
        pos2 = [Number(trip.leg2LiveMeta.current_lat), Number(trip.leg2LiveMeta.current_lon)];
      } else if (inboundPath2.length >= 2) {
        pos2 = interpolateAlongPath(inboundPath2, 0.65);
      } else if (interStop) {
        pos2 = [interStop.lat, interStop.lon];
      }

      const arr1Mod = Number(trip?.arrMinOfDay || 0) + delay1;
      const walkReadyMod = arr1Mod + mctMin;
      const dep2Mod = Number(trip?.arrMinOfDay || 0) + gapMin + delay2;
      const marginMin = Math.round(dep2Mod - walkReadyMod);
      const canCatch = marginMin >= 0;

      outcome = {
        code: canCatch ? "LIVE_OK" : "LIVE_RISK",
        tone: canCatch ? "safe" : "danger",
        badge: canCatch ? "LIVE · CONNECTION ON TRACK" : "LIVE · CONNECTION AT RISK",
        headline: canCatch
          ? `Train 1 ETA ${fmtMinOfDay(arr1Mod)} → platform ready ${fmtMinOfDay(walkReadyMod)} (+${marginMin}m before Train 2 at ${fmtMinOfDay(dep2Mod)})`
          : `Projected ${Math.abs(marginMin)}m short! Train 1 ETA ${fmtMinOfDay(arr1Mod)} (+${Math.round(mctMin)}m walk = ${fmtMinOfDay(walkReadyMod)}) vs Train 2 ${fmtMinOfDay(dep2Mod)}`,
        detail: `Train 1 near ${trip?.leg1LiveMeta?.current_station_name || "en route"} · Train 2 near ${trip?.leg2LiveMeta?.current_station_name || transfer}.`,
        firstArriver: arr1Mod < dep2Mod - 10 ? `Train 1 expected at ${transfer} before Train 2 departs` : `Train 2 expected to depart ${transfer} before Train 1 completes transfer`,
        t1Clock: `ETA ${fmtMinOfDay(arr1Mod)}`,
        t2Clock: `Dep ${fmtMinOfDay(dep2Mod)}`
      };
    }

    return { stops1, stops2, path1, path2, inboundPath2, pos1, pos2, interStop, transfer, dest, board, outcome, t1Phase, t2Phase };
  }, [trip, stations, isSim]);

  // Initialize Leaflet map once
  useEffect(() => {
    if (!containerRef.current || mapRef.current) return;
    const map = L.map(containerRef.current, {
      center: [26.5, 80.5],
      zoom: 6,
      zoomControl: true
    });

    L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
      attribution: "&copy; OpenStreetMap contributors",
      maxZoom: 18
    }).addTo(map);

    const railLayer = L.tileLayer("https://{s}.tiles.openrailwaymap.org/standard/{z}/{x}/{y}.png", {
      attribution: "&copy; OpenRailwayMap",
      maxZoom: 18,
      opacity: 0.78
    }).addTo(map);

    const group = L.layerGroup().addTo(map);
    mapRef.current = map;
    layersRef.current = group;
    railTileRef.current = railLayer;

    setTimeout(() => map.invalidateSize(), 200);

    return () => {
      map.remove();
      mapRef.current = null;
    };
  }, []);

  useEffect(() => {
    const map = mapRef.current;
    const rail = railTileRef.current;
    if (!map || !rail) return;
    if (showRailOverlay) {
      if (!map.hasLayer(rail)) rail.addTo(map);
    } else if (map.hasLayer(rail)) {
      map.removeLayer(rail);
    }
  }, [showRailOverlay]);

  // Draw tracks, intermediate stations, interchange pin, and BOTH live moving trains
  useEffect(() => {
    const map = mapRef.current;
    const group = layersRef.current;
    if (!map || !group) return;
    group.clearLayers();

    const { stops1, stops2, path1, path2, inboundPath2, pos1, pos2, interStop, transfer, outcome, t1Phase, t2Phase } = geo;

    // 1. Train 1 route (solid blue)
    if (path1.length >= 2) {
      L.polyline(path1, { color: "#0B57D0", weight: 5, opacity: 0.92 }).addTo(group);
    }

    // 2. Train 2 inbound approach track (soft amber dotted — shows where Train 2 is arriving from!)
    if (inboundPath2.length >= 2) {
      L.polyline(inboundPath2, { color: "#D97706", weight: 3.5, opacity: 0.65, dashArray: "4, 7" }).addTo(group);
    }

    // 3. Train 2 onward route (bold orange dashed)
    if (path2.length >= 2) {
      L.polyline(path2, { color: "#F59E0B", weight: 4.8, opacity: 0.95, dashArray: "10, 6" }).addTo(group);
    }

    // 4. Intermediate stations for Train 1
    stops1.forEach((st, idx) => {
      const isBoard = idx === 0;
      if (st.code === transfer) return;
      const w = weatherByCode[st.code];
      const wLine =
        w && Number.isFinite(Number(w.minVisibilityM))
          ? `<br/>Visibility: <b>${Math.round(Number(w.minVisibilityM))} m</b> (${escapeHtml(w.fogCategory)})`
          : "";
      const timeLine =
        st.departure || st.arrival
          ? `<br/>Sched: ${escapeHtml(st.arrival || "—")} / ${escapeHtml(st.departure || "—")}`
          : "";
      const pfLine = st.platform ? ` · PF ${escapeHtml(st.platform)}` : "";
      const safeCode = escapeHtml(st.code);
      const safeName = escapeHtml(st.name);

      if (isBoard) {
        L.marker([st.lat, st.lon], { icon: makeLandmarkIcon("#16a34a", "#ffffff", "S") })
          .bindPopup(`<b>Board Here · ${safeCode}</b><br/>${safeName}${timeLine}${pfLine}${wLine}`)
          .bindTooltip(`Board: ${safeCode}`, { direction: "top", offset: [0, -14] })
          .addTo(group);
      } else {
        L.circleMarker([st.lat, st.lon], {
          radius: 5.5,
          color: "#0B57D0",
          weight: 2,
          fillColor: "#ffffff",
          fillOpacity: 1
        })
          .bindPopup(`<b>${safeCode} · ${safeName}</b><br/>Train 1 intermediate stop${timeLine}${pfLine}${wLine}`)
          .bindTooltip(`${safeCode} · ${safeName}`, { direction: "top" })
          .addTo(group);
      }
    });

    // 5. Train 2 intermediate stations + Destination
    stops2.forEach((st, idx) => {
      if (st.code === transfer) return;
      const isDest = idx === stops2.length - 1;
      const w = weatherByCode[st.code];
      const wLine =
        w && Number.isFinite(Number(w.minVisibilityM))
          ? `<br/>Visibility: <b>${Math.round(Number(w.minVisibilityM))} m</b> (${escapeHtml(w.fogCategory)})`
          : "";
      const timeLine =
        st.arrival || st.departure
          ? `<br/>Sched: ${escapeHtml(st.arrival || "—")} / ${escapeHtml(st.departure || "—")}`
          : "";
      const pfLine = st.platform ? ` · PF ${escapeHtml(st.platform)}` : "";
      const safeCode = escapeHtml(st.code);
      const safeName = escapeHtml(st.name);

      if (isDest) {
        L.marker([st.lat, st.lon], { icon: makeLandmarkIcon("#0B1F3A", "#ffffff", "D") })
          .bindPopup(`<b>Final Destination · ${safeCode}</b><br/>${safeName}${timeLine}${pfLine}${wLine}`)
          .bindTooltip(`Dest: ${safeCode}`, { direction: "top", offset: [0, -14] })
          .addTo(group);
      } else {
        L.circleMarker([st.lat, st.lon], {
          radius: 5.5,
          color: "#D97706",
          weight: 2,
          fillColor: "#FFFBEB",
          fillOpacity: 1
        })
          .bindPopup(`<b>${safeCode} · ${safeName}</b><br/>Train 2 stop${timeLine}${pfLine}${wLine}`)
          .bindTooltip(`${safeCode} · ${safeName}`, { direction: "top" })
          .addTo(group);
      }
    });

    // 6. Highlighted Interchange Station (color reflects live outcome!)
    if (interStop) {
      const ringColor =
        outcome.code === "MISSED" ? "#dc2626" : outcome.code === "CAUGHT" ? "#16a34a" : "#FF9900";
      const w = weatherByCode[interStop.code];
      const wLine =
        w && Number.isFinite(Number(w.minVisibilityM))
          ? `<br/>Fog visibility: <b>${Math.round(Number(w.minVisibilityM))} m</b> (${escapeHtml(w.fogCategory)})`
          : "";
      L.circleMarker([interStop.lat, interStop.lon], {
        radius: 20,
        color: ringColor,
        weight: 2.5,
        fillColor: ringColor,
        fillOpacity: 0.24
      }).addTo(group);

      L.marker([interStop.lat, interStop.lon], {
        icon: makeLandmarkIcon(ringColor, "#0B1F3A", outcome.code === "MISSED" ? "✕" : outcome.code === "CAUGHT" ? "✓" : "⇄"),
        zIndexOffset: 600
      })
        .bindPopup(
          `<b>INTERCHANGE · ${escapeHtml(interStop.code)} (${escapeHtml(interStop.name)})</b><br/>` +
            `<b>${escapeHtml(outcome.badge)}</b><br/>${escapeHtml(outcome.headline)}${wLine}`
        )
        .bindTooltip(`Interchange: ${escapeHtml(interStop.code)}`, {
          permanent: true,
          direction: "bottom",
          offset: [0, 15],
          className: "fm-inter-tip"
        })
        .addTo(group);
    }

    // 7. Live Moving Train 1 Marker
    if (pos1) {
      const delayTxt = trip?.mu != null ? `+${Math.round(Number(trip.mu))}m` : "Live";
      const statusTag = t1Phase === "ARRIVED" ? `T1 ${trip?.leg1?.train} · Arrived` : `T1 ${trip?.leg1?.train} · ${delayTxt}`;
      const curStn = trip?.leg1LiveMeta?.current_station_name
        ? `<br/>Near: <b>${escapeHtml(trip.leg1LiveMeta.current_station_name)}</b>`
        : "";
      L.marker(pos1, {
        icon: makePulseIcon("#0B57D0", statusTag),
        zIndexOffset: 1000
      })
        .bindPopup(
          `<b>🚆 Train 1 · ${escapeHtml(trip?.leg1?.train)}</b><br/>${escapeHtml(trip?.leg1?.trainName || "Feeder Train")}${curStn}<br/>` +
            `Status: <b>${escapeHtml(outcome.t1Clock)}</b> (Delay ${escapeHtml(delayTxt)})`
        )
        .addTo(group);
    }

    // 8. Live Moving Train 2 Marker
    if (pos2) {
      const delay2 =
        trip?.muConn == null || trip?.leg2DataStatus === "MISSING" || trip?.leg2DataStatus === "UNKNOWN"
          ? "Sched."
          : Number(trip.muConn) > 0
            ? `+${Math.round(Number(trip.muConn))}m`
            : "On time";
      const tag2 =
        t2Phase === "DEPARTED"
          ? `T2 ${trip?.leg2?.train} · DEPARTED!`
          : t2Phase === "AT_INTERCHANGE"
            ? `T2 ${trip?.leg2?.train} · At ${transfer}`
            : `T2 ${trip?.leg2?.train} · ${delay2}`;
      const pinColor2 = t2Phase === "DEPARTED" && outcome.code === "MISSED" ? "#dc2626" : "#D97706";
      const curStn2 = trip?.leg2LiveMeta?.current_station_name
        ? `<br/>Near: <b>${escapeHtml(trip.leg2LiveMeta.current_station_name)}</b>`
        : "";
      L.marker(pos2, {
        icon: makePulseIcon(pinColor2, tag2),
        zIndexOffset: 950
      })
        .bindPopup(
          `<b>🚆 Train 2 · ${escapeHtml(trip?.leg2?.train)}</b><br/>${escapeHtml(trip?.leg2?.trainName || "Connecting Train")}${curStn2}<br/>` +
            `Status: <b>${escapeHtml(outcome.t2Clock)}</b> (${escapeHtml(delay2)})`
        )
        .addTo(group);
    }

    // 9. Optional Nearby Hotel Markers (OSM Overpass — locations only, availability not verified)
    if (Array.isArray(hotels)) {
      hotels.forEach((h) => {
        const hLat = Number(h?.lat);
        const hLon = Number(h?.lon);
        if (!Number.isFinite(hLat) || !Number.isFinite(hLon)) return;
        const addrLine = h.address ? `<br/>${escapeHtml(h.address)}` : "";
        const phoneLine = h.phone ? `<br/>Tel: ${escapeHtml(h.phone)}` : "";
        const distLine = h.distanceM != null ? ` · ${Math.round(Number(h.distanceM))} m` : "";
        L.marker([hLat, hLon], {
          icon: makeLandmarkIcon("#0f766e", "#ffffff", "H"),
          zIndexOffset: 400
        })
          .bindPopup(
            `<b>${escapeHtml(h.name)}</b><br/>${escapeHtml(String(h.category || "lodging").replace("_", " "))}${distLine}${addrLine}${phoneLine}` +
              `<br/><i>Locations only — availability not verified</i>`
          )
          .bindTooltip(`${escapeHtml(h.name)}`, { direction: "top" })
          .addTo(group);
      });
    }
  }, [geo, trip, isSim, weatherByCode, hotels]);

  const fitAll = () => {
    const map = mapRef.current;
    if (!map) return;
    const pts = [...geo.path1, ...geo.inboundPath2, ...geo.path2];
    if (geo.pos1) pts.push(geo.pos1);
    if (geo.pos2) pts.push(geo.pos2);
    if (pts.length >= 2) {
      map.fitBounds(L.latLngBounds(pts), { padding: [55, 55] });
    } else if (pts.length === 1) {
      map.setView(pts[0], 9);
    }
  };

  useEffect(() => {
    fitAll();
  }, [trip?.tripId]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !focusTarget) return;
    if (focusTarget === "all") fitAll();
    if (focusTarget === "t1" && geo.pos1) map.flyTo(geo.pos1, 9, { duration: 0.7 });
    if (focusTarget === "t2" && geo.pos2) map.flyTo(geo.pos2, 9, { duration: 0.7 });
    if (focusTarget === "inter" && geo.interStop) map.flyTo([geo.interStop.lat, geo.interStop.lon], 10, { duration: 0.7 });
  }, [focusTarget, focusSeq]);

  const { outcome } = geo;
  const topBackup = options?.[0];

  return (
    <div className="map-shell">
      <div ref={containerRef} className="leaflet-canvas" />

      {/* FLOATING LIVE INTERCHANGE OUTCOME HUD (Top-Left of Map) */}
      <div className={`map-outcome-hud hud-${outcome.tone}`}>
        <div className="hud-top">
          <span className="hud-badge">{outcome.badge}</span>
          {isSim && <span className="hud-clock">Clock {fmtClock(trip?.simNowMin)}</span>}
        </div>
        <div className="hud-headline">{outcome.headline}</div>
        <div className="hud-detail">{outcome.detail}</div>
        <div className="hud-meta">
          <span>🚆 T1: <strong>{outcome.t1Clock}</strong></span>
          <span>🚆 T2: <strong>{outcome.t2Clock}</strong></span>
        </div>
        <div className="hud-first">{outcome.firstArriver}</div>
        {outcome.code === "MISSED" && topBackup && (
          <div className="hud-backup">
            Next Catchable Backup: <strong>{topBackup.depLabel} · {topBackup.train} {topBackup.name}</strong> (Wait ~{topBackup.waitMin}m)
          </div>
        )}
      </div>

      {/* Floating Focus Toolbar */}
      <div className="map-controls">
        <button type="button" className="map-btn" onClick={fitAll}>
          <Compass size={14} /> Whole Route
        </button>
        {geo.pos1 && (
          <button
            type="button"
            className="map-btn blue"
            onClick={() => mapRef.current?.flyTo(geo.pos1, 9, { duration: 0.7 })}
          >
            <Train size={14} /> Train 1
          </button>
        )}
        {geo.interStop && (
          <button
            type="button"
            className="map-btn orange"
            onClick={() => mapRef.current?.flyTo([geo.interStop.lat, geo.interStop.lon], 10, { duration: 0.7 })}
          >
            <LocateFixed size={14} /> Interchange ({geo.transfer})
          </button>
        )}
        {geo.pos2 && (
          <button
            type="button"
            className="map-btn"
            onClick={() => mapRef.current?.flyTo(geo.pos2, 9, { duration: 0.7 })}
          >
            <Train size={14} /> Train 2
          </button>
        )}
        <button
          type="button"
          className={`map-btn ${showRailOverlay ? "active" : ""}`}
          onClick={() => setShowRailOverlay((v) => !v)}
        >
          <Layers size={14} /> Rail Lines {showRailOverlay ? "ON" : "OFF"}
        </button>
      </div>

      {/* Floating Legend */}
      <div className="map-legend">
        <span><i className="lg-line blue" /> Train 1 ({trip?.leg1?.train})</span>
        <span><i className="lg-line orange" /> Train 2 ({trip?.leg2?.train})</span>
        <span><i className="lg-dot inter" /> Interchange ({geo.transfer})</span>
        <span>🚆 Live Moving Trains</span>
      </div>
    </div>
  );
}
