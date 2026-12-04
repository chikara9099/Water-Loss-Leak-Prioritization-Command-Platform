import * as maplibregl from "maplibre-gl";
import type { GeoJSONSource, Map as MLMap } from "maplibre-gl";
import "maplibre-gl/dist/maplibre-gl.css";
import { Crosshair, Hospital, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import boundaries from "../../mock/static/dma_boundaries.geojson.json";
import master from "../../mock/static/dma_master.json";
import sitesRaw from "../../mock/static/critical_sites.json";
import { reportCounts, sensorFor, tierOf } from "../data";
import type { Queue, QueueItem } from "../types";

const TIER_HEX = ["", "#FF5470", "#F5B544", "#38BDF8", "#5B648A"];
const CENTER: [number, number] = [90.395, 23.79];
// Offline style: no tiles, no glyphs. Labels are HTML markers.
const STYLE: maplibregl.StyleSpecification = { version: 8, sources: {}, layers: [{ id: "bg", type: "background", paint: { "background-color": "#0B1130" } }] };

type Sites = { site_id: string; name: string; site_type: string; dma_id: string; lat: number; lon: number }[];
type Master = { dma_id: string; name: string; centroid_lat: number; centroid_lon: number }[];

export function MapCanvas(props: { q: Queue; selected: string | null; hovered: string | null; onSelect: (d: string) => void; onHover: (d: string | null) => void; big?: boolean }) {
  const { q, selected, hovered, big } = props;
  const el = useRef<HTMLDivElement>(null);
  const map = useRef<MLMap | null>(null);
  const markers = useRef<maplibregl.Marker[]>([]);
  const [ready, setReady] = useState(false);
  const [sites, setSites] = useState(false);
  const [cluster, setCluster] = useState<QueueItem | null>(null);
  const cb = useRef(props);
  cb.current = props;
  const byDma = useMemo(() => new Map(q.items.map((i) => [i.dma_id, i])), [q]);

  const fc = useMemo(() => ({
    type: "FeatureCollection" as const,
    features: (boundaries as GeoJSON.FeatureCollection).features.map((f) => {
      const id = String(f.properties?.dma_id);
      const it = byDma.get(id);
      const stale = !!it && (it.patterns.includes("stale_data") || it.roles_missing.length > 0 || !!sensorFor(q, id));
      return { ...f, properties: { ...f.properties, tier: it ? tierOf(it.rank_score) : 4, stale: stale ? 1 : 0, sel: id === selected ? 1 : 0, hov: id === hovered ? 1 : 0 } };
    }),
  }), [byDma, selected, hovered, q]);

  useEffect(() => {
    if (!el.current) return;
    const m = new maplibregl.Map({ container: el.current, style: STYLE, center: CENTER, zoom: big ? 11.9 : 10.6, attributionControl: false, dragRotate: false });
    map.current = m;
    m.on("load", () => {
      m.addSource("dma", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
      m.addSource("sites", { type: "geojson", data: { type: "FeatureCollection", features: (sitesRaw as Sites).map((s) => ({ type: "Feature", properties: { t: s.site_type, name: s.name, dma: s.dma_id }, geometry: { type: "Point", coordinates: [s.lon, s.lat] } })) } });
      const tc: maplibregl.ExpressionSpecification = ["match", ["get", "tier"], 1, TIER_HEX[1], 2, TIER_HEX[2], 3, TIER_HEX[3], TIER_HEX[4]];
      m.addLayer({ id: "dma-fill", type: "fill", source: "dma", paint: { "fill-color": tc, "fill-opacity": ["case", ["==", ["get", "sel"], 1], 0.6, ["==", ["get", "hov"], 1], 0.5, 0.35] } });
      m.addLayer({ id: "dma-line", type: "line", source: "dma", filter: ["==", ["get", "stale"], 0], paint: { "line-color": tc, "line-width": ["case", ["==", ["get", "sel"], 1], 2.5, 1.5] } });
      m.addLayer({ id: "dma-stale", type: "line", source: "dma", filter: ["==", ["get", "stale"], 1], paint: { "line-color": "#F5B544", "line-width": ["case", ["==", ["get", "sel"], 1], 2.5, 1.5], "line-dasharray": [2, 2] } });
      m.addLayer({ id: "sites", type: "circle", source: "sites", layout: { visibility: "none" }, paint: { "circle-radius": 3, "circle-color": ["match", ["get", "t"], "school", "#0B1130", "#8D97B8"], "circle-stroke-color": "#8D97B8", "circle-stroke-width": 1 } });
      m.on("click", "dma-fill", (e) => { const id = e.features?.[0]?.properties?.dma_id; if (id) cb.current.onSelect(String(id)); });
      m.on("mousemove", "dma-fill", (e) => { m.getCanvas().style.cursor = "pointer"; const id = e.features?.[0]?.properties?.dma_id; cb.current.onHover(id ? String(id) : null); });
      m.on("mouseleave", "dma-fill", () => { m.getCanvas().style.cursor = ""; cb.current.onHover(null); });
      const pop = new maplibregl.Popup({ closeButton: false, closeOnClick: false });
      m.on("mouseenter", "sites", (e) => { const f = e.features?.[0]; if (f) pop.setLngLat((f.geometry as GeoJSON.Point).coordinates as [number, number]).setText(`${f.properties?.name} (${f.properties?.t})`).addTo(m); });
      m.on("mouseleave", "sites", () => pop.remove());
      setReady(true);
    });
    return () => m.remove();
  }, [big]);

  useEffect(() => { if (ready) (map.current!.getSource("dma") as GeoJSONSource).setData(fc as GeoJSON.FeatureCollection); }, [fc, ready]);
  useEffect(() => {
    if (!ready) return;
    map.current!.setLayoutProperty("sites", "visibility", sites ? "visible" : "none");
    map.current!.setFilter("sites", ["==", ["get", "dma"], selected ?? ""]);
  }, [sites, ready, selected]);

  // one HTML marker per DMA: rank chip, name on hover/selection, report count
  useEffect(() => {
    if (!ready) return;
    markers.current.forEach((mk) => mk.remove());
    markers.current = [];
    for (const d of master as Master) {
      const it = byDma.get(d.dma_id);
      if (!it) continue;
      const n = document.createElement("div");
      n.className = "dma-label";
      n.dataset.dma = d.dma_id;
      n.style.setProperty("--tier", `var(--p${tierOf(it.rank_score)})`);
      n.title = `${it.rank} · ${d.name}`;
      n.innerHTML = `<span class="r">${it.rank}</span><span class="nm">${d.name}</span>`;
      const rc = reportCounts(it);
      if (rc && rc.raw >= 3) {
        const b = document.createElement("button");
        b.className = "rc";
        b.title = `${rc.raw} reports, ${rc.incidents} independent`;
        b.textContent = `${rc.raw} reports`;
        b.onclick = (e) => { e.stopPropagation(); setCluster(it); };
        n.appendChild(b);
      }
      n.onmouseenter = () => cb.current.onHover(d.dma_id);
      n.onmouseleave = () => cb.current.onHover(null);
      n.onclick = () => cb.current.onSelect(d.dma_id);
      markers.current.push(new maplibregl.Marker({ element: n, anchor: "bottom", offset: [0, -12] }).setLngLat([d.centroid_lon, d.centroid_lat]).addTo(map.current!));
    }
    paint();
  }, [byDma, ready]); // eslint-disable-line react-hooks/exhaustive-deps

  const paint = () => {
    for (const mk of markers.current) {
      const n = mk.getElement();
      const id = n.dataset.dma;
      n.classList.toggle("sel", id === cb.current.selected);
      n.classList.toggle("show", id === cb.current.selected || id === cb.current.hovered);
    }
  };
  useEffect(paint, [selected, hovered]);
  useEffect(() => {
    if (!ready || !selected) return;
    const d = (master as Master).find((x) => x.dma_id === selected);
    if (d) map.current!.easeTo({ center: [d.centroid_lon, d.centroid_lat], duration: 400 });
  }, [selected, ready]);

  const rc = cluster ? reportCounts(cluster) : null;
  return (
    <div className={`mapbox ${big ? "big" : ""}`}>
      <div ref={el} className="map" aria-label="DMA map" />
      <div className="maptools">
        <button className={`icobtn sm ${sites ? "on" : ""}`} onClick={() => setSites((s) => !s)} aria-pressed={sites} aria-label="Critical sites in selected DMA" title="Critical sites in selected DMA"><Hospital className="ico sm" /></button>
        <button className="icobtn sm" onClick={() => map.current?.flyTo({ center: CENTER, zoom: big ? 11.9 : 10.6, duration: 400 })} aria-label="Recentre" title="Recentre"><Crosshair className="ico sm" /></button>
      </div>
      {big && (
        <div className="maplegend overlay">
          {[1, 2, 3, 4].map((t) => <span key={t}><span className="sw" style={{ ["--tier" as string]: `var(--p${t})` }} />P{t}</span>)}
          <span><span className="sw dash" />feed stale</span>
          <span className="faint">synthetic DMA areas</span>
        </div>
      )}
      {cluster && rc && (
        <div className="popover overlay" role="dialog" aria-label="Report cluster">
          <div className="row"><h4 className="grow">Reports near {cluster.name}</h4><button className="icobtn sm" onClick={() => setCluster(null)} aria-label="Close"><X className="ico sm" /></button></div>
          <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>Duplicates are grouped, not counted twice</div>
          <div className="funnel">
            {[["Raw reports", rc.raw], ["Distinct messages", rc.distinct], ["Independent incidents", rc.incidents]].map(([l, v], k) => (
              <div key={String(l)} className="barrow" style={{ gridTemplateColumns: "1fr 80px 28px" }}>
                <span>{l}</span><span className={`track ${k < 2 ? "dim" : ""}`}><span style={{ width: `${(Number(v) / rc.raw) * 100}%` }} /></span><span className="mono hi" style={{ justifySelf: "end" }}>{v}</span>
              </div>
            ))}
          </div>
          {q.reports_needing_review.length > 0 && <div className="footnote">Location review: <span className="mono">{q.reports_needing_review.join(", ")}</span></div>}
        </div>
      )}
    </div>
  );
}
