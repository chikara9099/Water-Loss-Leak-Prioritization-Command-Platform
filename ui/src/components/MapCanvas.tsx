import * as maplibregl from "maplibre-gl";
import type { GeoJSONSource, Map as MLMap } from "maplibre-gl";
import "maplibre-gl/dist/maplibre-gl.css";
import { Crosshair, Hospital, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { reportCounts, sensorFor, tierOf } from "../data";
import { useCtx } from "../store";
import { cssVar, type Theme } from "../theme";
import type { Queue, QueueItem } from "../types";

// Street basemap: OpenStreetMap standard raster tiles. No key needed; attribution is required and shown.
// (CARTO's free basemaps now need an API key, so they are not used.) One tile set serves both themes:
// light = desaturated, dark = brightness inverted + hue turned back (water stays blue, parks green).
// If the tiles cannot load (no internet at the venue), the map keeps working on the plain background:
// polygons, labels and sites never depend on the tiles. VITE_BASEMAP=off skips the tiles entirely.
const BASEMAP_ON = import.meta.env.VITE_BASEMAP !== "off";
const ATTRIBUTION = "© OpenStreetMap contributors";
const TILE_TIMEOUT_MS = 8000;
const OSM_TILES = ["https://tile.openstreetmap.org/{z}/{x}/{y}.png"];

const rasterPaint = (theme: Theme) => theme === "dark"
  ? { "raster-brightness-min": 1, "raster-brightness-max": 0, "raster-hue-rotate": 180, "raster-saturation": -0.55, "raster-contrast": 0.1, "raster-opacity": 0.78 }
  : { "raster-brightness-min": 0.05, "raster-brightness-max": 1, "raster-hue-rotate": 0, "raster-saturation": -0.65, "raster-contrast": -0.1, "raster-opacity": 0.95 };

const style = (theme: Theme): maplibregl.StyleSpecification => ({
  version: 8,
  sources: BASEMAP_ON ? { osm: { type: "raster", tiles: OSM_TILES, tileSize: 256, maxzoom: 19 } } : {},
  layers: [
    { id: "bg", type: "background", paint: { "background-color": cssVar("--map-bg") } },
    ...(BASEMAP_ON ? [{ id: "osm", type: "raster" as const, source: "osm", paint: { ...rasterPaint(theme), "raster-fade-duration": 150 } }] : []),
  ],
});

/** bounding box of every DMA polygon, so the view always frames the whole network */
function boundsOf(fc: GeoJSON.FeatureCollection): maplibregl.LngLatBoundsLike | null {
  let w = Infinity, s = Infinity, e = -Infinity, n = -Infinity;
  for (const f of fc.features) {
    if (f.geometry.type !== "Polygon") continue;
    for (const [x, y] of f.geometry.coordinates[0]) { w = Math.min(w, x); e = Math.max(e, x); s = Math.min(s, y); n = Math.max(n, y); }
  }
  return Number.isFinite(w) ? [[w, s], [e, n]] : null;
}

type Basemap = "loading" | "ok" | "offline" | "off";
const tierColor = (): maplibregl.ExpressionSpecification =>
  ["match", ["get", "tier"], 1, cssVar("--p1"), 2, cssVar("--p2"), 3, cssVar("--p3"), cssVar("--p4")];

export function MapCanvas(props: { q: Queue; theme: Theme; selected: string | null; hovered: string | null; onSelect: (d: string) => void; onHover: (d: string | null) => void; big?: boolean }) {
  const { q, theme, selected, hovered, big } = props;
  const ctx = useCtx();
  const el = useRef<HTMLDivElement>(null);
  const map = useRef<MLMap | null>(null);
  const markers = useRef<maplibregl.Marker[]>([]);
  const [ready, setReady] = useState(false);
  const [sites, setSites] = useState(false);
  const [cluster, setCluster] = useState<QueueItem | null>(null);
  const [basemap, setBasemap] = useState<Basemap>(BASEMAP_ON ? "loading" : "off");
  const bounds = useMemo(() => boundsOf(ctx.dma_boundaries), [ctx.dma_boundaries]);
  const boundsRef = useRef(bounds);
  boundsRef.current = bounds;
  const padding = big ? 80 : 28;
  const frame = (duration = 400) => { if (boundsRef.current) map.current?.fitBounds(boundsRef.current, { padding, duration, maxZoom: 14 }); };
  const cb = useRef(props);
  cb.current = props;
  const byDma = useMemo(() => new Map(q.items.map((i) => [i.dma_id, i])), [q]);

  const fc = useMemo(() => ({
    type: "FeatureCollection" as const,
    features: ctx.dma_boundaries.features.map((f) => {
      const id = String(f.properties?.dma_id);
      const it = byDma.get(id);
      const stale = !!it && (it.patterns.includes("stale_data") || it.roles_missing.length > 0 || !!sensorFor(ctx, id));
      return { ...f, properties: { ...f.properties, tier: it ? tierOf(it.rank_score) : 4, stale: stale ? 1 : 0, sel: id === selected ? 1 : 0, hov: id === hovered ? 1 : 0 } };
    }),
  }), [byDma, selected, hovered, ctx]);

  useEffect(() => {
    if (!el.current) return;
    const m = new maplibregl.Map({
      container: el.current, style: style(cb.current.theme), attributionControl: false, dragRotate: false,
      bounds: boundsRef.current ?? [[90.33, 23.7], [90.45, 23.88]], fitBoundsOptions: { padding },
    });
    map.current = m;

    // basemap health: one loaded tile = ok; errors or silence = offline, hide the layer, keep the map usable
    let tileOk = false, errors = 0;
    const offline = () => { if (tileOk || !m.getLayer("osm")) return; m.setLayoutProperty("osm", "visibility", "none"); setBasemap("offline"); };
    const timer = BASEMAP_ON ? window.setTimeout(offline, TILE_TIMEOUT_MS) : 0;
    m.on("sourcedata", (e) => {
      if (e.sourceId === "osm" && e.tile && !tileOk) { tileOk = true; clearTimeout(timer); setBasemap("ok"); }
    });
    m.on("error", (e) => {
      if ((e as unknown as { sourceId?: string }).sourceId !== "osm") return;
      if (++errors >= 3) offline();
    });
    m.on("zoomend", () => declutter());
    m.on("resize", () => declutter());

    m.on("load", () => {
      m.addSource("dma", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
      m.addSource("sites", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
      const tc = tierColor();
      m.addLayer({ id: "dma-fill", type: "fill", source: "dma", paint: { "fill-color": tc, "fill-opacity": ["case", ["==", ["get", "sel"], 1], 0.6, ["==", ["get", "hov"], 1], 0.5, 0.35] } });
      m.addLayer({ id: "dma-line", type: "line", source: "dma", filter: ["==", ["get", "stale"], 0], paint: { "line-color": tc, "line-width": ["case", ["==", ["get", "sel"], 1], 2.5, 1.5] } });
      m.addLayer({ id: "dma-stale", type: "line", source: "dma", filter: ["==", ["get", "stale"], 1], paint: { "line-color": cssVar("--feed-stale"), "line-width": ["case", ["==", ["get", "sel"], 1], 2.5, 1.5], "line-dasharray": [2, 2] } });
      m.addLayer({ id: "sites", type: "circle", source: "sites", layout: { visibility: "none" }, paint: { "circle-radius": 3, "circle-color": ["match", ["get", "t"], "school", cssVar("--map-bg"), cssVar("--text-muted")], "circle-stroke-color": cssVar("--text-muted"), "circle-stroke-width": 1 } });
      m.on("click", "dma-fill", (e) => { const id = e.features?.[0]?.properties?.dma_id; if (id) cb.current.onSelect(String(id)); });
      m.on("mousemove", "dma-fill", (e) => { m.getCanvas().style.cursor = "pointer"; const id = e.features?.[0]?.properties?.dma_id; cb.current.onHover(id ? String(id) : null); });
      m.on("mouseleave", "dma-fill", () => { m.getCanvas().style.cursor = ""; cb.current.onHover(null); });
      const pop = new maplibregl.Popup({ closeButton: false, closeOnClick: false });
      m.on("mouseenter", "sites", (e) => { const f = e.features?.[0]; if (f) pop.setLngLat((f.geometry as GeoJSON.Point).coordinates as [number, number]).setText(`${f.properties?.name} (${f.properties?.t})`).addTo(m); });
      m.on("mouseleave", "sites", () => pop.remove());
      setReady(true);
    });
    return () => { clearTimeout(timer); m.remove(); };
  }, [big]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => { if (ready) (map.current!.getSource("dma") as GeoJSONSource).setData(fc as GeoJSON.FeatureCollection); }, [fc, ready]);
  useEffect(() => {
    if (!ready) return;
    (map.current!.getSource("sites") as GeoJSONSource).setData({
      type: "FeatureCollection",
      features: ctx.critical_sites.map((s) => ({ type: "Feature", properties: { t: s.site_type, name: s.name, dma: s.dma_id }, geometry: { type: "Point", coordinates: [s.lon, s.lat] } })),
    });
  }, [ctx.critical_sites, ready]);
  // theme switch: canvas layers do not read CSS, so repaint them from the new variables
  useEffect(() => {
    if (!ready) return;
    const m = map.current!;
    const tc = tierColor();
    m.setPaintProperty("bg", "background-color", cssVar("--map-bg"));
    if (m.getLayer("osm")) for (const [k, v] of Object.entries(rasterPaint(theme))) m.setPaintProperty("osm", k, v);
    m.setPaintProperty("dma-fill", "fill-color", tc);
    m.setPaintProperty("dma-line", "line-color", tc);
    m.setPaintProperty("dma-stale", "line-color", cssVar("--feed-stale"));
    m.setPaintProperty("sites", "circle-color", ["match", ["get", "t"], "school", cssVar("--map-bg"), cssVar("--text-muted")]);
    m.setPaintProperty("sites", "circle-stroke-color", cssVar("--text-muted"));
  }, [theme, ready]);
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
    for (const d of ctx.dma_master) {
      const it = byDma.get(d.dma_id);
      if (!it) continue;
      const n = document.createElement("div");
      n.className = "dma-label";
      n.dataset.dma = d.dma_id;
      n.dataset.rank = String(it.rank);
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
      markers.current.push(new maplibregl.Marker({ element: n, anchor: "center" }).setLngLat([d.centroid_lon, d.centroid_lat]).addTo(map.current!));
    }
    paint();
  }, [byDma, ready, ctx.dma_master]); // eslint-disable-line react-hooks/exhaustive-deps

  const paint = () => {
    for (const mk of markers.current) {
      const n = mk.getElement();
      const id = n.dataset.dma;
      n.classList.toggle("sel", id === cb.current.selected);
      n.classList.toggle("show", id === cb.current.selected || id === cb.current.hovered);
    }
    declutter();
  };

  /** place labels best rank first: above the DMA, else below, right or left, whichever does not overlap */
  const declutter = () => {
    const m = map.current;
    if (!m) return;
    const GAP = 12;
    const placed: { x1: number; y1: number; x2: number; y2: number }[] = [];
    const sorted = [...markers.current].sort((a, b) => {
      const ea = a.getElement(), eb = b.getElement();
      // the selected label keeps its preferred spot; the rest go by rank
      const sa = ea.classList.contains("sel") ? -1 : Number(ea.dataset.rank);
      const sb = eb.classList.contains("sel") ? -1 : Number(eb.dataset.rank);
      return sa - sb;
    });
    for (const mk of sorted) {
      const n = mk.getElement();
      const p = m.project(mk.getLngLat());
      const w = n.offsetWidth, h = n.offsetHeight;
      const options: [number, number][] = [[0, -(h / 2 + GAP)], [0, h / 2 + GAP], [w / 2 + GAP, 0], [-(w / 2 + GAP), 0]];
      const box = ([dx, dy]: [number, number]) => ({ x1: p.x + dx - w / 2 - 2, y1: p.y + dy - h / 2 - 2, x2: p.x + dx + w / 2 + 2, y2: p.y + dy + h / 2 + 2 });
      const free = options.find((o) => { const b = box(o); return !placed.some((r) => b.x1 < r.x2 && b.x2 > r.x1 && b.y1 < r.y2 && b.y2 > r.y1); }) ?? options[0];
      mk.setOffset(free);
      placed.push(box(free));
    }
  };
  useEffect(paint, [selected, hovered]);
  useEffect(() => {
    if (!ready || !selected) return;
    const d = ctx.dma_master.find((x) => x.dma_id === selected);
    if (d) map.current!.easeTo({ center: [d.centroid_lon, d.centroid_lat], duration: 400 });
  }, [selected, ready]);

  const rc = cluster ? reportCounts(cluster) : null;
  return (
    <div className={`mapbox ${big ? "big" : ""}`}>
      <div ref={el} className="map" aria-label="DMA map" />
      <div className="maptools">
        <button className={`icobtn sm ${sites ? "on" : ""}`} onClick={() => setSites((s) => !s)} aria-pressed={sites} aria-label="Critical sites in selected DMA" title="Critical sites in selected DMA"><Hospital className="ico sm" /></button>
        <button className="icobtn sm" onClick={() => frame()} aria-label="Show all DMAs" title="Show all DMAs"><Crosshair className="ico sm" /></button>
      </div>
      {basemap === "ok" && <div className="attrib">{ATTRIBUTION}</div>}
      {basemap === "offline" && <div className="attrib" title="Map tiles could not load: no internet? Polygons and labels still work">street map offline</div>}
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
