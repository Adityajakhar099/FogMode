import React, { useEffect, useMemo, useRef, useState } from "react";
import L from "leaflet";
import "leaflet/dist/leaflet.css";
import { Compass, Layers, LocateFixed, Train } from "lucide-react";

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

function buildFallbackStops(fromCode, toCode, stationsMap) {
  const from = String(fromCode || "").toUpperCase();
  const to = String(toCode || "").toUpperCase();
  const iA = DEMO_CORRIDOR_ORDER.indexOf(from);
  const iB = DEMO_CORRIDOR_ORDER.indexOf(to);
  let codes = [];
  if (iA >= 0 && iB >= 0) {
    const step = iB >= iA ? 1 : -1;
    for (let i = iA; step > 0 ? i <= iB : i >= iB; i += step) {
      codes.push(DEMO_CORRIDOR_ORDER[i]);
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
      <div class="fm-pulse-pin" style="--pin-color:${color}">
        <span class="fm-pulse-ring"></span>
        <span class="fm-pulse-core">🚆</span>
        <span class="fm-pulse-tag">${label}</span>
      </div>
    `,
    iconSize: [32, 32],
    iconAnchor: [16, 16]
  });
}

function makeLandmarkIcon(bg, border, text) {
  return L.divIcon({
    className: "fm-landmark-wrap",
    html: `<div class="fm-landmark" style="background:${bg};border-color:${border}">${text}</div>`,
    iconSize: [28, 28],
    iconAnchor: [14, 14]
  });
}

export default function JourneyMap({ trip, stations, isSim, focusTarget, focusSeq }) {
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

  // Resolve stops & track paths for both legs
  const geo = useMemo(() => {
    const leg1 = trip?.leg1 || {};
    const leg2 = trip?.leg2 || {};
    const transfer = String(trip?.transferStn || "CNB").toUpperCase();
    const dest = String(trip?.destStn || "PRYJ").toUpperCase();
    const board = String(leg1.boardingStn || leg1.origin || "NDLS").toUpperCase();

    const stops1 =
      leg1.mapStops?.length >= 2
        ? leg1.mapStops.map((s) => ({ ...s, lat: Number(s.lat), lon: Number(s.lon) }))
        : buildFallbackStops(board, transfer, stations);

    const stops2 =
      leg2.mapStops?.length >= 2
        ? leg2.mapStops.map((s) => ({ ...s, lat: Number(s.lat), lon: Number(s.lon) }))
        : buildFallbackStops(transfer, dest, stations);

    const path1 =
      leg1.mapPath?.length >= 2
        ? leg1.mapPath.map(([la, lo]) => [Number(la), Number(lo)])
        : stops1.map((s) => [s.lat, s.lon]);

    const path2 =
      leg2.mapPath?.length >= 2
        ? leg2.mapPath.map(([la, lo]) => [Number(la), Number(lo)])
        : stops2.map((s) => [s.lat, s.lon]);

    // Live Train 1 position
    let pos1 = null;
    if (trip?.leg1LiveMeta?.current_lat != null && trip?.leg1LiveMeta?.current_lon != null) {
      pos1 = [Number(trip.leg1LiveMeta.current_lat), Number(trip.leg1LiveMeta.current_lon)];
    } else if (isSim && path1.length >= 2) {
      const frac = Math.min(0.98, Math.max(0.05, Number(trip?.simNowMin || 30) / 240));
      pos1 = interpolateAlongPath(path1, frac);
    } else if (path1.length >= 2) {
      pos1 = interpolateAlongPath(path1, 0.55);
    }

    // Live Train 2 position
    let pos2 = null;
    if (trip?.leg2LiveMeta?.current_lat != null && trip?.leg2LiveMeta?.current_lon != null) {
      pos2 = [Number(trip.leg2LiveMeta.current_lat), Number(trip.leg2LiveMeta.current_lon)];
    } else if (stops2.length > 0) {
      pos2 = [stops2[0].lat, stops2[0].lon];
    }

    const interStop =
      stops1.find((s) => s.code === transfer) ||
      stops2.find((s) => s.code === transfer) ||
      (stations?.[transfer]
        ? { code: transfer, name: stations[transfer].name, lat: Number(stations[transfer].lat), lon: Number(stations[transfer].lon) }
        : null);

    return { stops1, stops2, path1, path2, pos1, pos2, interStop, transfer, dest, board };
  }, [trip, stations, isSim]);

  // Initialize Leaflet map once
  useEffect(() => {
    if (!containerRef.current || mapRef.current) return;
    const map = L.map(containerRef.current, {
      center: [26.5, 80.5],
      zoom: 6,
      zoomControl: true
    });

    L.tileLayer("https://{s}.basemaps.cartocdn.com/rastertiles/voyager/{z}/{x}/{y}{r}.png", {
      attribution: "&copy; OpenStreetMap &copy; CARTO",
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

    // Ensure proper size after layout settles
    setTimeout(() => map.invalidateSize(), 200);

    return () => {
      map.remove();
      mapRef.current = null;
    };
  }, []);

  // Toggle OpenRailwayMap track layer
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

  // Draw routes, intermediate stations, interchange pin, and live trains
  useEffect(() => {
    const map = mapRef.current;
    const group = layersRef.current;
    if (!map || !group) return;
    group.clearLayers();

    const { stops1, stops2, path1, path2, pos1, pos2, interStop, transfer } = geo;

    // 1. Train 1 route (solid blue)
    if (path1.length >= 2) {
      L.polyline(path1, { color: "#0B57D0", weight: 5, opacity: 0.9 }).addTo(group);
    }

    // 2. Train 2 route (warm orange dashed)
    if (path2.length >= 2) {
      L.polyline(path2, { color: "#F59E0B", weight: 4.5, opacity: 0.92, dashArray: "10, 7" }).addTo(group);
    }

    // 3. Intermediate stations for Train 1
    stops1.forEach((st, idx) => {
      const isBoard = idx === 0;
      const isInter = st.code === transfer;
      if (isInter) return; // drawn as special landmark below
      const w = weatherByCode[st.code];
      const wLine = w ? `<br/>Visibility: <b>${Math.round(w.minVisibilityM)} m</b> (${w.fogCategory})` : "";
      const timeLine = st.departure || st.arrival ? `<br/>Sched: ${st.arrival || "—"} / ${st.departure || "—"}` : "";
      const pfLine = st.platform ? ` · PF ${st.platform}` : "";

      if (isBoard) {
        L.marker([st.lat, st.lon], { icon: makeLandmarkIcon("#16a34a", "#ffffff", "S") })
          .bindPopup(`<b>Board Here · ${st.code}</b><br/>${st.name}${timeLine}${pfLine}${wLine}`)
          .bindTooltip(`Board: ${st.code}`, { direction: "top", offset: [0, -14] })
          .addTo(group);
      } else {
        L.circleMarker([st.lat, st.lon], {
          radius: 5.5,
          color: "#0B57D0",
          weight: 2,
          fillColor: "#ffffff",
          fillOpacity: 1
        })
          .bindPopup(`<b>${st.code} · ${st.name}</b><br/>Train 1 intermediate stop${timeLine}${pfLine}${wLine}`)
          .bindTooltip(`${st.code} · ${st.name}`, { direction: "top" })
          .addTo(group);
      }
    });

    // 4. Intermediate stations + Destination for Train 2
    stops2.forEach((st, idx) => {
      const isInter = st.code === transfer;
      const isDest = idx === stops2.length - 1;
      if (isInter) return;
      const w = weatherByCode[st.code];
      const wLine = w ? `<br/>Visibility: <b>${Math.round(w.minVisibilityM)} m</b> (${w.fogCategory})` : "";
      const timeLine = st.arrival || st.departure ? `<br/>Sched: ${st.arrival || "—"} / ${st.departure || "—"}` : "";
      const pfLine = st.platform ? ` · PF ${st.platform}` : "";

      if (isDest) {
        L.marker([st.lat, st.lon], { icon: makeLandmarkIcon("#0B1F3A", "#ffffff", "D") })
          .bindPopup(`<b>Final Destination · ${st.code}</b><br/>${st.name}${timeLine}${pfLine}${wLine}`)
          .bindTooltip(`Dest: ${st.code}`, { direction: "top", offset: [0, -14] })
          .addTo(group);
      } else {
        L.circleMarker([st.lat, st.lon], {
          radius: 5.5,
          color: "#D97706",
          weight: 2,
          fillColor: "#FFFBEB",
          fillOpacity: 1
        })
          .bindPopup(`<b>${st.code} · ${st.name}</b><br/>Train 2 stop${timeLine}${pfLine}${wLine}`)
          .bindTooltip(`${st.code} · ${st.name}`, { direction: "top" })
          .addTo(group);
      }
    });

    // 5. Highlighted Interchange Station Pin
    if (interStop) {
      const w = weatherByCode[interStop.code];
      const wLine = w ? `<br/>Fog visibility: <b>${Math.round(w.minVisibilityM)} m</b> (${w.fogCategory})` : "";
      L.circleMarker([interStop.lat, interStop.lon], {
        radius: 18,
        color: "#FF9900",
        weight: 2,
        fillColor: "#FF9900",
        fillOpacity: 0.22
      }).addTo(group);

      L.marker([interStop.lat, interStop.lon], {
        icon: makeLandmarkIcon("#FF9900", "#0B1F3A", "⇄"),
        zIndexOffset: 600
      })
        .bindPopup(
          `<b>CHANGE TRAINS HERE · ${interStop.code}</b><br/>${interStop.name}<br/>` +
            `Train 1 Arr: <b>${trip?.leg1?.schedArr || "—"}</b> · Train 2 Dep: <b>${trip?.leg2?.schedDep || "—"}</b><br/>` +
            `Transfer gap: <b>${Math.round(Number(trip?.gapMin || 0))} min</b>${wLine}`
        )
        .bindTooltip(`Interchange: ${interStop.code}`, { permanent: true, direction: "bottom", offset: [0, 14], className: "fm-inter-tip" })
        .addTo(group);
    }

    // 6. Live Moving Train 1 Marker
    if (pos1) {
      const delayTxt = trip?.mu != null ? `+${Math.round(Number(trip.mu))}m` : "Live";
      const curStn = trip?.leg1LiveMeta?.current_station_name
        ? `<br/>Near: <b>${trip.leg1LiveMeta.current_station_name}</b>`
        : isSim
          ? `<br/>Simulated position along route`
          : "";
      const spd = trip?.leg1LiveMeta?.speed_kmh != null ? ` · ${trip.leg1LiveMeta.speed_kmh} km/h` : "";
      L.marker(pos1, {
        icon: makePulseIcon("#0B57D0", `T1 ${trip?.leg1?.train || ""} · ${delayTxt}`),
        zIndexOffset: 1000
      })
        .bindPopup(
          `<b>🚆 Train 1 · ${trip?.leg1?.train}</b><br/>${trip?.leg1?.trainName || "Feeder Train"}${curStn}${spd}<br/>` +
            `Projected delay at ${transfer}: <b>${delayTxt}</b>`
        )
        .addTo(group);
    }

    // 7. Live Moving Train 2 Marker
    if (pos2) {
      const delay2 = trip?.muConn != null && Number(trip.muConn) > 0 ? `+${Math.round(Number(trip.muConn))}m` : "On time";
      const curStn2 = trip?.leg2LiveMeta?.current_station_name
        ? `<br/>Near: <b>${trip.leg2LiveMeta.current_station_name}</b>`
        : "";
      L.marker(pos2, {
        icon: makePulseIcon("#D97706", `T2 ${trip?.leg2?.train || ""} · ${delay2}`),
        zIndexOffset: 900
      })
        .bindPopup(
          `<b>🚆 Train 2 · ${trip?.leg2?.train}</b><br/>${trip?.leg2?.trainName || "Connecting Train"}${curStn2}<br/>` +
            `Departs ${transfer}: <b>${trip?.leg2?.schedDep || "—"}</b> (${delay2})`
        )
        .addTo(group);
    }
  }, [geo, trip, isSim, weatherByCode]);

  // Fit bounds when trip first loads or user clicks a focus button
  const fitAll = () => {
    const map = mapRef.current;
    if (!map) return;
    const pts = [...geo.path1, ...geo.path2];
    if (geo.pos1) pts.push(geo.pos1);
    if (geo.pos2) pts.push(geo.pos2);
    if (pts.length >= 2) {
      map.fitBounds(L.latLngBounds(pts), { padding: [46, 46] });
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

  return (
    <div className="map-shell">
      <div ref={containerRef} className="leaflet-canvas" />

      {/* Floating Focus Toolbar */}
      <div className="map-controls">
        <button type="button" className="map-btn" onClick={fitAll} title="Fit entire two-train journey">
          <Compass size={14} /> Whole Route
        </button>
        {geo.pos1 && (
          <button
            type="button"
            className="map-btn blue"
            onClick={() => mapRef.current?.flyTo(geo.pos1, 9, { duration: 0.7 })}
          >
            <Train size={14} /> Live Train 1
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
            <Train size={14} /> Live Train 2
          </button>
        )}
        <button
          type="button"
          className={`map-btn ${showRailOverlay ? "active" : ""}`}
          onClick={() => setShowRailOverlay((v) => !v)}
          title="Toggle live railway tracks overlay"
        >
          <Layers size={14} /> Rail Lines {showRailOverlay ? "ON" : "OFF"}
        </button>
      </div>

      {/* Floating Legend */}
      <div className="map-legend">
        <span><i className="lg-line blue" /> Train 1 ({trip?.leg1?.train})</span>
        <span><i className="lg-line orange" /> Train 2 ({trip?.leg2?.train})</span>
        <span><i className="lg-dot inter" /> Interchange ({geo.transfer})</span>
        <span>🚆 Live Train</span>
      </div>
    </div>
  );
}
