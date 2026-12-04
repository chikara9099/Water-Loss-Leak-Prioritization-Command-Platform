// k6 load test for the NRW Command API.
//
//   docker compose --profile load run --rm k6                  (inside compose, hits http://api:8000)
//   k6 run -e BASE_URL=http://localhost:8000 ops/k6/load.js     (k6 installed locally)
//   k6 run -e PROFILE=smoke ops/k6/load.js                      (quick 20 s check)
//   make load-compose                                           (steady 20 users, then the 20 -> 50 ramp)
//   make load-fallback                                          (intel stopped: fallback ranker under load)
//
// Read-heavy operator traffic: most requests read the queue, some open a DMA detail,
// the context, the system page and the case list. Writes (replay) are not load-tested on
// purpose: replay resets state and would make the numbers meaningless.
// The summary is written to <RESULTS_DIR>/k6-<RUN>-summary.json (RUN defaults to the profile) and printed.
import http from "k6/http";
import { check, group, sleep } from "k6";
import { Trend, Rate, Counter } from "k6/metrics";

const BASE = (__ENV.BASE_URL || "http://localhost:8000") + "/api/v1";
const PROFILE = __ENV.PROFILE || "load";
const RUN = __ENV.RUN || PROFILE;

const queueLatency = new Trend("queue_latency", true);
const dmaLatency = new Trend("dma_latency", true);
const fallbackRate = new Rate("queue_from_fallback");
const queueItems = new Counter("queue_items_seen");

const profiles = {
  smoke: { stages: [{ duration: "20s", target: 5 }] },
  // a normal shift: 20 operators, held. Also used for the intel-down run (make load-fallback)
  steady: {
    stages: [
      { duration: "15s", target: 20 },
      { duration: "1m", target: 20 },
      { duration: "10s", target: 0 },
    ],
  },
  load: {
    stages: [
      { duration: "30s", target: 20 },  // ramp to 20 operators
      { duration: "1m", target: 20 },   // hold
      { duration: "30s", target: 50 },  // peak (incident surge)
      { duration: "1m", target: 50 },
      { duration: "20s", target: 0 },   // ramp down
    ],
  },
};

const thresholds = {
  http_req_failed: ["rate<0.01"],                 // < 1 % errors
  "http_req_duration{name:queue}": ["p(95)<800"], // queue p95 under 800 ms
  "http_req_duration{name:dma}": ["p(95)<800"],
  checks: ["rate>0.99"],
};
// EXPECT_FALLBACK=1 (intel stopped): almost every queue answer must come from the fallback ranker
if (__ENV.EXPECT_FALLBACK === "1") thresholds.queue_from_fallback = ["rate>0.95"];

export const options = {
  stages: profiles[PROFILE].stages,
  thresholds,
  summaryTrendStats: ["avg", "min", "med", "p(90)", "p(95)", "p(99)", "max"],
};

export function setup() {
  const res = http.get(`${BASE}/queue`);
  check(res, { "setup: queue 200": (r) => r.status === 200 });
  let dmas = ["DMA-01"];
  try {
    const items = res.json("items") || [];
    if (items.length) dmas = items.map((i) => i.dma_id);
  } catch (e) {}
  return { dmas };
}

export default function (data) {
  group("operator reads queue", () => {
    const r = http.get(`${BASE}/queue`, { tags: { name: "queue" } });
    queueLatency.add(r.timings.duration);
    const ok = check(r, {
      "queue 200": (x) => x.status === 200,
      "queue has items": (x) => (x.json("items") || []).length > 0,
    });
    if (ok) {
      fallbackRate.add(r.json("source") === "fallback");
      queueItems.add((r.json("items") || []).length);
    }
  });

  const roll = Math.random();
  if (roll < 0.5) {
    const dma = data.dmas[Math.floor(Math.random() * data.dmas.length)];
    const r = http.get(`${BASE}/dma/${dma}?days=60`, { tags: { name: "dma" } });
    dmaLatency.add(r.timings.duration);
    check(r, { "dma 200": (x) => x.status === 200 });
  } else if (roll < 0.65) {
    const r = http.get(`${BASE}/context`, { tags: { name: "context" } });
    check(r, { "context 200": (x) => x.status === 200 });
  } else if (roll < 0.85) {
    const r = http.get(`${BASE}/cases`, { tags: { name: "cases" } });
    check(r, { "cases 200": (x) => x.status === 200 });
  } else {
    const r = http.get(`${BASE}/system`, { tags: { name: "system" } });
    check(r, { "system 200": (x) => x.status === 200 });
  }

  sleep(1 + Math.random()); // operator think time
}

export function handleSummary(data) {
  const out = __ENV.SUMMARY_PATH || `${__ENV.RESULTS_DIR || "ops/results"}/k6-${RUN}-summary.json`;
  const m = data.metrics;
  const pick = (name, stat) => (m[name] && m[name].values[stat] !== undefined ? m[name].values[stat] : null);
  const lines = [
    `k6 ${RUN} run (profile ${PROFILE}) against ${BASE}`,
    `requests:        ${pick("http_reqs", "count")} (${(pick("http_reqs", "rate") || 0).toFixed(1)}/s)`,
    `failed:          ${((pick("http_req_failed", "rate") || 0) * 100).toFixed(2)} %`,
    `latency p50/p95: ${(pick("http_req_duration", "med") || 0).toFixed(1)} / ${(pick("http_req_duration", "p(95)") || 0).toFixed(1)} ms`,
    `queue p95:       ${(pick("queue_latency", "p(95)") || 0).toFixed(1)} ms`,
    `dma p95:         ${(pick("dma_latency", "p(95)") || 0).toFixed(1)} ms`,
    `fallback share:  ${((pick("queue_from_fallback", "rate") || 0) * 100).toFixed(1)} %`,
  ];
  lines.push("thresholds:");
  for (const [name, metric] of Object.entries(m)) {
    for (const [rule, res] of Object.entries(metric.thresholds || {})) {
      lines.push(`  ${res.ok ? "PASS" : "FAIL"}  ${name}: ${rule}`);
    }
  }
  return { stdout: lines.join("\n") + "\n", [out]: JSON.stringify(data, null, 2) };
}
