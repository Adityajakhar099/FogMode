import React from "react";
import { describe, expect, it, vi, beforeEach } from "vitest";
import { render } from "@testing-library/react";

const capturedPopups = vi.hoisted(() => []);
const capturedIcons = vi.hoisted(() => []);

vi.mock("leaflet/dist/leaflet.css", () => ({}));
vi.mock("leaflet", () => {
  const layerStub = () => {
    const obj = {
      addTo: () => obj,
      bindPopup: (html) => {
        capturedPopups.push(String(html));
        return obj;
      },
      bindTooltip: () => obj,
      clearLayers: () => {},
      remove: () => {}
    };
    return obj;
  };
  return {
    default: {
      map: () => ({
        setView: () => {},
        fitBounds: () => {},
        remove: () => {},
        hasLayer: () => false,
        removeLayer: () => {},
        flyTo: () => {},
        invalidateSize: () => {}
      }),
      tileLayer: layerStub,
      layerGroup: layerStub,
      polyline: layerStub,
      circleMarker: layerStub,
      marker: layerStub,
      latLngBounds: (pts) => pts,
      divIcon: (opts) => {
        capturedIcons.push(String(opts?.html || ""));
        return opts;
      }
    }
  };
});

import JourneyMap from "../src/JourneyMap";

beforeEach(() => {
  capturedPopups.length = 0;
  capturedIcons.length = 0;
});

describe("JourneyMap — XSS Escaping & Missing Delay Honesty", () => {
  it("escapes HTML in train names/stations and renders Sched. instead of On time when muConn is null", () => {
    const trip = {
      transferStn: "CNB",
      destStn: "PRYJ",
      gapMin: 45,
      mctMin: 20,
      simNowMin: 60,
      mu: 12,
      muConn: null,
      leg2DataStatus: "MISSING",
      leg1: {
        train: "12424",
        trainName: "<script>alert(1)</script>Rajdhani",
        boardingStn: "NDLS"
      },
      leg2: {
        train: "12418",
        trainName: "Prayagraj Exp"
      }
    };
    const stations = {
      NDLS: { name: "New Delhi", lat: 28.64, lon: 77.22 },
      CNB: { name: "Kanpur <b>Central</b>", lat: 26.45, lon: 80.35 },
      LKO: { name: "Lucknow", lat: 26.83, lon: 80.92 },
      PRYJ: { name: "Prayagraj", lat: 25.44, lon: 81.83 }
    };

    const hotels = [
      { id: "n1", name: "Safe <img src=x> Inn", category: "hotel", lat: 26.451, lon: 80.351, distanceM: 220, phone: "+91 512 123456" }
    ];

    render(<JourneyMap trip={trip} stations={stations} options={[]} hotels={hotels} isSim={true} />);

    const allHtml = [...capturedPopups, ...capturedIcons].join("\n");
    expect(allHtml).not.toContain("<script>");
    expect(allHtml).not.toContain("<img ");
    expect(allHtml).toContain("&lt;script&gt;");
    expect(allHtml).toContain("Sched.");
    expect(allHtml).toContain("availability not verified");
    expect(allHtml).toContain("+91 512 123456");
    // Train 2 must NOT claim "On time" when muConn is null / MISSING
    const t2Popup = capturedPopups.find((p) => p.includes("12418"));
    expect(t2Popup).toBeDefined();
    expect(t2Popup).not.toContain("On time");
  });
});
