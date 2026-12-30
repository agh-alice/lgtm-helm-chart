#!/usr/bin/env python3
"""Check that an installed stack works: do alerts and dashboards have data, and do
app metrics, logs and traces sent over OTLP arrive and link to each other?

Needs only kubectl (current context or $KUBECONFIG) and the standard library.
Exit code 1 if the app round trip fails, and with --strict also if a target is down,
a dashboard is empty or a required alert has no data. Some series exist only while
something is broken, so 100% is not expected.

    scripts/check_stack.py -n observability --json before.json
    scripts/check_stack.py -n observability --compare before.json
"""
import argparse
import concurrent.futures as cf
import json
import re
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager

SERVICES = {
    "prom": "prom-stack-prometheus:9090",
    "loki": "loki:3100",
    "tempo": "tempo:3200",
    "otlp": "otel-node-collector-collector:4318",
}


def http(url, data=None, timeout=15):
    """Return (status, parsed JSON or text); HTTP errors are returned, not raised."""
    headers = {"Content-Type": "application/json"} if data is not None else {}
    body = json.dumps(data).encode() if data is not None else None
    try:
        with urllib.request.urlopen(urllib.request.Request(url, body, headers), timeout=timeout) as r:
            status, raw = r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read().decode(errors="replace")
    try:
        return status, json.loads(raw)
    except ValueError:
        return status, raw


@contextmanager
def cluster_urls(namespace, services):
    """Reach each Service through the Kubernetes API and yield {name: base URL}."""
    p = subprocess.Popen(["kubectl", "proxy", "--port=0"],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        line = p.stdout.readline()
        m = re.search(r"127\.0\.0\.1:\d+", line)
        if not m:
            raise SystemExit(f"kubectl proxy failed: {line or p.stderr.read()}")
        base = f"http://{m.group(0)}/api/v1/namespaces/{namespace}/services"
        yield {name: f"{base}/{service}/proxy" for name, service in services.items()}
    finally:
        p.terminate()


def query(prom, expr):
    """Return the number of series, or None if the query is invalid."""
    status, out = http(f"{prom}/api/v1/query?" + urllib.parse.urlencode({"query": expr}))
    if status != 200 or not isinstance(out, dict):
        return None
    result = out["data"]["result"]
    return 1 if out["data"]["resultType"] == "scalar" else len(result)


def selectors(prom, expr):
    """Return every vector selector in a PromQL expression, as canonical strings."""
    status, out = http(f"{prom}/api/v1/parse_query?" + urllib.parse.urlencode({"query": expr}))
    if status != 200:
        return set()
    found = set()

    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == "vectorSelector" or (node.get("type") == "matrixSelector" and node.get("matchers")):
                parts = (f'{json.dumps(m["name"])}{m["type"]}{json.dumps(m["value"])}' for m in node["matchers"])
                found.add("{" + ",".join(sorted(parts)) + "}")
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(out["data"])
    return found


def fill_variables(expr):
    """Replace Grafana variables so that a panel query can run outside Grafana."""
    expr = re.sub(r'(=~|!~|!=|=)\s*"[^"]*\$[^"]*"', '=~".*"', expr)
    expr = re.sub(r"\$\{?__range(_s)?\}?", "1h", expr)
    expr = re.sub(r"\[\s*\$\{?\w+(:\w+)?\}?", "[5m", expr)
    return re.sub(r"\$\{?\w+(:\w+)?\}?", "5", expr)


def dashboard_queries():
    """Yield (dashboard title, query) for each Prometheus panel query."""
    out = subprocess.run(["kubectl", "get", "configmap", "-A", "-l", "grafana_dashboard=1", "-o", "json"],
                         check=True, capture_output=True, text=True).stdout
    for cm in json.loads(out)["items"]:
        for name, text in (cm.get("data") or {}).items():
            if not name.endswith(".json"):
                continue
            board = json.loads(text)
            stack = [board.get("panels", []), board.get("rows", [])]
            while stack:
                node = stack.pop()
                if isinstance(node, list):
                    stack.extend(node)
                elif isinstance(node, dict):
                    if isinstance(node.get("expr"), str) and "|=" not in node["expr"]:
                        yield board["title"], fill_variables(node["expr"])
                    stack.extend(node.values())


def coverage(prom, pool):
    """Measure which alert, recording-rule and dashboard queries have data."""
    rules = [r for g in http(f"{prom}/api/v1/rules")[1]["data"]["groups"] for r in g["rules"]]
    sel = dict(zip([r["name"] + "|" + r["query"] for r in rules],
                   pool.map(lambda r: selectors(prom, r["query"]), rules)))
    unique = sorted(set().union(*sel.values()))
    has = dict(zip(unique, pool.map(lambda s: bool(query(prom, f"count({s})")), unique)))
    result = {"alerts": {}, "recording": {}, "dashboards": {}, "targets_down": []}
    result["rules_failing"] = sorted(f'{r["name"]}: {r.get("lastError", "")}' for r in rules if r["health"] == "err")
    for r in rules:
        s = sel[r["name"] + "|" + r["query"]]
        kind = "alerts" if r["type"] == "alerting" else "recording"
        ok = all(has[x] for x in s)
        result[kind][r["name"]] = result[kind].get(r["name"], True) and ok
    panels = sorted(set(dashboard_queries()))
    for (title, expr), n in zip(panels, pool.map(lambda p: query(prom, p[1]), panels)):
        result["dashboards"].setdefault(title, {})[expr] = n
    # The collectors scrape, so ask for "up" rather than for Prometheus' own targets.
    down = http(f"{prom}/api/v1/query?" + urllib.parse.urlencode({"query": "up == 0"}))[1]["data"]["result"]
    result["targets_down"] = sorted(f'{t["metric"].get("job")} {t["metric"].get("instance")}' for t in down)
    return result


def attributes(**kv):
    return [{"key": k.replace("_", "."), "value": {"stringValue": v}} for k, v in kv.items()]


def round_trip(url, wait=180):
    """Send one metric, log and trace as an app would, then look each of them up.

    Most arrive within seconds. Span metrics take about a minute, because Tempo
    calculates them from the traces and sends them on at intervals.
    """
    trace, span, app = secrets.token_hex(16), secrets.token_hex(8), "check-" + secrets.token_hex(3)
    now = str(time.time_ns())
    res = {"attributes": attributes(service_name=app)}
    sent = {
        "metrics": {"resourceMetrics": [{"resource": res, "scopeMetrics": [{"metrics": [
            {"name": "check_value", "gauge": {"dataPoints": [{"timeUnixNano": now, "asDouble": 1}]}},
            {"name": "check_duration", "histogram": {"aggregationTemporality": 2, "dataPoints": [
                {"startTimeUnixNano": now, "timeUnixNano": now, "count": "1", "sum": 0.01,
                 "explicitBounds": [0.1], "bucketCounts": ["1", "0"],
                 "exemplars": [{"timeUnixNano": now, "asDouble": 0.01, "traceId": trace, "spanId": span}]}]}}]}]}]},
        "logs": {"resourceLogs": [{"resource": res, "scopeLogs": [{"logRecords": [
            {"timeUnixNano": now, "body": {"stringValue": "check log line"}, "traceId": trace, "spanId": span}]}]}]},
        "traces": {"resourceSpans": [{"resource": res, "scopeSpans": [{"spans": [
            {"traceId": trace, "spanId": span, "name": "check", "kind": 2,
             "startTimeUnixNano": now, "endTimeUnixNano": str(int(now) + 5_000_000)}]}]}]},
    }
    results = {f"send {k}": http(f"{url['otlp']}/v1/{k}", v)[0] == 200 for k, v in sent.items()}

    def loki(q):
        status, out = http(f"{url['loki']}/loki/api/v1/query_range?" + urllib.parse.urlencode({"query": q, "limit": 5}))
        return status == 200 and bool(out["data"]["result"])

    def exemplar():
        # Grafana links an exemplar to its trace by this label (datasources.yaml).
        ask = urllib.parse.urlencode({"query": f'{{__name__=~"check_duration.*",job="{app}"}}',
                                      "start": time.time() - 600, "end": time.time() + 60})
        found = http(f"{url['prom']}/api/v1/query_exemplars?{ask}")[1]["data"]
        return any(e["labels"].get("trace_id") == trace for series in found for e in series["exemplars"])

    # The query that the README offers for the link from a trace to its logs.
    from_trace = (f'{{service_name=~".+"}} | label_format hit=`{{{{ __line__ | contains "{trace}" }}}}`'
                  f' | hit=`true` or trace_id=`{trace}`')
    checks = {
        "exemplar with trace_id in Prometheus": exemplar,
        "log found by the README's query": lambda: loki(from_trace),
        "metric in Prometheus": lambda: bool(query(url["prom"], f'{{__name__=~"check_value.*",job="{app}"}}')),
        "log in Loki": lambda: loki(f'{{service_name="{app}"}}'),
        "trace in Tempo": lambda: http(f"{url['tempo']}/api/traces/{trace}")[0] == 200,
        "log found by trace id": lambda: loki(f'{{service_name=~".+"}} | trace_id = "{trace}"'),
        "span metrics in Prometheus": lambda: bool(query(url["prom"], f'traces_spanmetrics_calls_total{{service="{app}"}}')),
        "pod logs in Loki": lambda: loki('{k8s_namespace_name=~".+", k8s_pod_name=~".+"}')
                                    or loki('{k8s_namespace_name=~".+"} | k8s_pod_name != ""'),
    }
    deadline = time.time() + wait
    pending = dict(checks)
    while pending and time.time() < deadline:
        for name in [n for n, f in pending.items() if f()]:
            results[name] = True
            del pending[name]
        if pending:
            time.sleep(3)
    return results | {n: False for n in pending}


def summary(cov):
    boards = cov["dashboards"].values()
    return {
        "alerts with data": f'{sum(cov["alerts"].values())}/{len(cov["alerts"])}',
        "recording rules with data": f'{sum(cov["recording"].values())}/{len(cov["recording"])}',
        "dashboard queries with data": f'{sum(bool(v) for b in boards for v in b.values())}/{sum(len(b) for b in boards)}',
        "dashboard queries invalid": sum(v is None for b in boards for v in b.values()),
        "dashboards with no data": sorted(t for t, b in cov["dashboards"].items() if not any(b.values())),
    }


def lost(before, after):
    """List what had data in the first result and has none in the second."""
    out = [f"{k[:-1]} {n}" for k in ("alerts",) for n, ok in before[k].items() if ok and not after[k].get(n)]
    out += [f"recording {n}" for n, ok in before["recording"].items() if ok and not after["recording"].get(n)]
    for title, b in before["dashboards"].items():
        gone = sum(1 for e, ok in b.items() if ok and not after["dashboards"].get(title, {}).get(e))
        if gone:
            out.append(f"dashboard {title}: {gone} of {sum(bool(v) for v in b.values())} queries")
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("-n", "--namespace", default="observability")
    ap.add_argument("--json", help="write the full result to this file")
    ap.add_argument("--compare", help="earlier result; list what lost its data since")
    ap.add_argument("--coverage-only", action="store_true",
                    help="skip the test metric, log and trace; needs only Prometheus")
    ap.add_argument("--strict", action="store_true",
                    help="also fail on targets that are down, empty dashboards and --require-alert")
    ap.add_argument("--allow-empty", action="append", default=[], metavar="TITLE",
                    help="dashboard that may be empty with --strict")
    ap.add_argument("--require-alert", action="append", default=[], metavar="NAME",
                    help="alert that must have data with --strict")
    ap.add_argument("--service", action="append", default=[], metavar="NAME=SERVICE:PORT",
                    help="override a service, e.g. prom=my-prometheus:9090")
    args = ap.parse_args()
    services = dict(SERVICES)
    services.update(s.split("=", 1) for s in args.service)
    with cluster_urls(args.namespace, services) as url, cf.ThreadPoolExecutor(8) as pool:
        trip = {} if args.coverage_only else round_trip(url)
        cov = coverage(url["prom"], pool)
    for name, ok in trip.items():
        print(("ok    " if ok else "FAIL  ") + name)
    for name, value in summary(cov).items():
        print(f"{name}: {value}")
    for t in cov["targets_down"]:
        print("target down:", t)
    if args.json:
        with open(args.json, "w") as f:
            json.dump({"round_trip": trip} | cov, f, indent=1)
    if args.compare:
        with open(args.compare) as f:
            gone = lost(json.load(f), cov)
        print(f"lost since {args.compare}: {len(gone)}")
        print("\n".join("  " + g for g in gone))
    problems = [f"failed: {n}" for n, ok in trip.items() if not ok]
    if args.strict:
        problems += [f"target down: {t}" for t in cov["targets_down"]]
        problems += [f"rule fails: {r}" for r in cov["rules_failing"]]
        problems += [f"empty dashboard: {t}" for t in summary(cov)["dashboards with no data"] if t not in args.allow_empty]
        problems += [f"alert without data: {a}" for a in args.require_alert if not cov["alerts"].get(a)]
    print("\n".join(["", "PROBLEMS"] + problems) if problems else "\nall checks passed")
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
