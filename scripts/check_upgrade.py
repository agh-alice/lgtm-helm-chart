#!/usr/bin/env python3
"""Does stored data survive an upgrade of the chart?

    scripts/check_upgrade.py -n observability mark   state.json   # before the upgrade
    scripts/check_upgrade.py -n observability verify state.json   # after it

"mark" stores a metric, a log line, a trace and a silence, and waits until each can be
read. "verify" looks them up again and compares the volumes. Exit code 1 if anything is
missing. Uses $KUBECONFIG or the current context.
"""
import argparse
import datetime
import json
import secrets
import subprocess
import sys
import time
import urllib.parse

import check_stack as stack

SERVICES = dict(stack.SERVICES, alertmanager="prom-stack-alertmanager:9093")


def wait(look, seconds):
    end = time.time() + seconds
    while True:
        try:
            if look():
                return True
        except (OSError, ValueError, KeyError):
            pass  # a service that is still starting; the deadline decides
        if time.time() > end:
            return False
        time.sleep(5)


def send(address, body):
    """Post until it is accepted. Pods are ready some seconds before their Service answers."""
    answer = [None, "no answer"]

    def accepted():
        answer[:] = stack.http(address, body)
        return answer[0] == 200

    if not wait(accepted, 180):
        sys.exit(f"{address} did not accept the test data: HTTP {answer[0]} {str(answer[1])[:300]}")
    return answer[1]


def lookups(url, state):
    """One function for each stored thing that tells whether it can be read."""
    name, trace, silence = state["name"], state["trace"], state["silence"]
    since = f'{state["time"] - 600}000000000'
    metric = urllib.parse.urlencode({"query": f'last_over_time({{"upgrade.marker", job="{name}"}}[6h])'})
    log = urllib.parse.urlencode({"query": f'{{service_name="{name}"}}', "start": since})
    return {
        "metric": lambda: stack.http(f'{url["prom"]}/api/v1/query?{metric}')[1]["data"]["result"],
        "log": lambda: stack.http(f'{url["loki"]}/loki/api/v1/query_range?{log}')[1]["data"]["result"],
        "trace": lambda: stack.http(f'{url["tempo"]}/api/traces/{trace}')[0] == 200,
        "silence": lambda: any(s["id"] == silence and s["status"]["state"] == "active"
                               for s in stack.http(f'{url["alertmanager"]}/api/v2/silences')[1]),
    }


def volumes(namespace):
    out = subprocess.run(["kubectl", "-n", namespace, "get", "pvc", "-o", "json"],
                         check=True, capture_output=True, text=True).stdout
    return {v["metadata"]["name"]: v["metadata"]["uid"] for v in json.loads(out)["items"]}


def store(url):
    name, trace, span = "upgrade-" + secrets.token_hex(3), secrets.token_hex(16), secrets.token_hex(8)
    now = time.time_ns()
    resource = {"attributes": stack.attributes(service_name=name)}
    bodies = {
        "metrics": {"resourceMetrics": [{"resource": resource, "scopeMetrics": [{"metrics": [
            {"name": "upgrade.marker", "gauge": {"dataPoints": [{"timeUnixNano": str(now), "asDouble": 1}]}}]}]}]},
        "logs": {"resourceLogs": [{"resource": resource, "scopeLogs": [{"logRecords": [
            {"timeUnixNano": str(now), "body": {"stringValue": "stored before the upgrade"}}]}]}]},
        "traces": {"resourceSpans": [{"resource": resource, "scopeSpans": [{"spans": [
            {"traceId": trace, "spanId": span, "name": "before", "kind": 2,
             "startTimeUnixNano": str(now), "endTimeUnixNano": str(now + 5_000_000)}]}]}]},
    }
    for signal, body in bodies.items():
        send(f'{url["otlp"]}/v1/{signal}', body)
    start = datetime.datetime.now(datetime.timezone.utc)
    silence = send(f'{url["alertmanager"]}/api/v2/silences', {
        "matchers": [{"name": "alertname", "value": name, "isRegex": False, "isEqual": True}],
        "startsAt": start.isoformat(), "endsAt": (start + datetime.timedelta(days=1)).isoformat(),
        "createdBy": "check_upgrade.py", "comment": "set before the upgrade"})["silenceID"]
    return {"name": name, "trace": trace, "silence": silence, "time": now // 10**9}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-n", "--namespace", default="observability")
    ap.add_argument("step", choices=["mark", "verify"])
    ap.add_argument("state")
    args = ap.parse_args()
    with stack.cluster_urls(args.namespace, SERVICES) as url:
        if args.step == "mark":
            state = dict(store(url), volumes=volumes(args.namespace))
            with open(args.state, "w") as f:
                json.dump(state, f)
        else:
            with open(args.state) as f:
                state = json.load(f)
        missing = []
        for what, look in lookups(url, state).items():
            ok = wait(look, 180)
            print("ok   " if ok else "FAIL ", what)
            missing += [] if ok else [what]
    if args.step == "verify":
        now = volumes(args.namespace)
        changed = [n for n, uid in state["volumes"].items() if now.get(n) != uid]
        print("ok   " if not changed else "FAIL ", f'{len(state["volumes"])} volumes', *changed)
        missing += changed
    sys.exit(1 if missing else 0)


if __name__ == "__main__":
    main()
