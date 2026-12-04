# Small Prometheus metrics: counters, gauges and histograms with labels, printed in the
# Prometheus text format at /metrics. Both services use it (no extra package needed).
import re
import threading
import time

lock = threading.Lock()
registry = []

# seconds; covers a cached queue (a few ms) up to a slow scoring run
DEFAULT_BUCKETS = [0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0]


def label_text(names, values):
    if not names:
        return ""
    parts = []
    for n, v in zip(names, values):
        v = str(v).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
        parts.append('%s="%s"' % (n, v))
    return "{" + ",".join(parts) + "}"


class Metric:
    kind = "untyped"

    def __init__(self, name, help_text, labels=()):
        self.name = name
        self.help = help_text
        self.labels = tuple(labels)
        self.values = {}
        registry.append(self)

    def key(self, labels):
        return tuple(str(labels.get(n, "")) for n in self.labels)

    def clear(self):
        with lock:
            self.values = {}


class Counter(Metric):
    kind = "counter"

    def inc(self, amount=1.0, **labels):
        k = self.key(labels)
        with lock:
            self.values[k] = self.values.get(k, 0.0) + amount

    def get(self, **labels):
        return self.values.get(self.key(labels), 0.0)

    def lines(self):
        out = []
        for k, v in sorted(self.values.items()):
            out.append("%s%s %s" % (self.name, label_text(self.labels, k), fmt(v)))
        return out


class Gauge(Counter):
    kind = "gauge"

    def set(self, value, **labels):
        with lock:
            self.values[self.key(labels)] = float(value)


class Histogram(Metric):
    kind = "histogram"

    def __init__(self, name, help_text, labels=(), buckets=None):
        super().__init__(name, help_text, labels)
        self.buckets = list(buckets or DEFAULT_BUCKETS)

    def observe(self, value, **labels):
        k = self.key(labels)
        with lock:
            item = self.values.get(k)
            if item is None:
                item = {"counts": [0] * len(self.buckets), "sum": 0.0, "count": 0}
                self.values[k] = item
            for i, b in enumerate(self.buckets):
                if value <= b:
                    item["counts"][i] += 1
            item["sum"] += value
            item["count"] += 1

    def count(self, **labels):
        item = self.values.get(self.key(labels))
        return item["count"] if item else 0

    def lines(self):
        out = []
        for k, item in sorted(self.values.items()):
            for b, c in zip(self.buckets, item["counts"]):
                out.append("%s_bucket%s %d" % (self.name, label_text(self.labels + ("le",), k + (fmt(b),)), c))
            out.append("%s_bucket%s %d" % (self.name, label_text(self.labels + ("le",), k + ("+Inf",)), item["count"]))
            out.append("%s_sum%s %s" % (self.name, label_text(self.labels, k), fmt(item["sum"])))
            out.append("%s_count%s %d" % (self.name, label_text(self.labels, k), item["count"]))
        return out


def fmt(x):
    if float(x).is_integer():
        return str(int(x))
    return repr(round(float(x), 6))


def render(metrics=None):
    out = []
    for m in metrics or registry:
        out.append("# HELP %s %s" % (m.name, m.help))
        out.append("# TYPE %s %s" % (m.name, m.kind))
        out.extend(m.lines())
    return "\n".join(out) + "\n"


# shared by both services
HTTP_DURATION = Histogram("http_request_duration_seconds", "HTTP request time by route",
                          ("service", "method", "path", "status"))
HTTP_REQUESTS = Counter("http_requests_total", "HTTP requests by route and status",
                        ("service", "method", "path", "status"))
# the same for the API under the names the first dashboard and alert rules use (ops/grafana, ops/prometheus)
API_DURATION = Histogram("api_request_duration_seconds", "API request time by route", ("method", "route"))
API_REQUESTS = Counter("api_http_requests_total", "API requests by route and status class",
                       ("method", "route", "status"))


def http_middleware(service):
    # times every request; the path is the route template (/api/v1/dma/{dma_id}), so ids do not
    # make a new series each
    async def middleware(request, call_next):
        start = time.perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            route = request.scope.get("route")
            path = route.path if route is not None else "unmatched"
            if path != "/metrics":
                labels = {"service": service, "method": request.method, "path": path, "status": status}
                seconds = time.perf_counter() - start
                HTTP_DURATION.observe(seconds, **labels)
                HTTP_REQUESTS.inc(**labels)
                if service == "api":
                    API_DURATION.observe(seconds, method=request.method, route=path)
                    API_REQUESTS.inc(method=request.method, route=path, status=str(status)[0] + "xx")
    return middleware


def mask_log_fields(fields):
    # report text and notes never go to the logs, and long digit runs (phone numbers) are hidden
    out = {}
    for k, v in fields.items():
        if k in ("text", "notes", "note", "row_preview"):
            out[k] = "[hidden]" if v else v
        elif isinstance(v, str):
            out[k] = re.sub(r"\d{7,}", lambda m: m.group(0)[:2] + "*" * (len(m.group(0)) - 2), v)
        else:
            out[k] = v
    return out
