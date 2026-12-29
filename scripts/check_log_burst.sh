#!/usr/bin/env bash
# Does a burst of logs survive while Loki is away?
#
#   scripts/check_log_burst.sh NAMESPACE
#
# Stops Loki, lets four pods write 300,000 numbered lines, more than the node collector's
# queue holds, starts Loki again and expects every line exactly there. Each pod stays under
# the 10 MiB at which the kubelet rotates its log. FOR TEST CLUSTERS ONLY.
set -euo pipefail
ns=${1:?namespace of the release}
want=300000

count() {
  local query='sum(count_over_time({k8s_namespace_name="log-burst"} |= "burst" [1h]))'
  kubectl get --raw "/api/v1/namespaces/$ns/services/loki:3100/proxy/loki/api/v1/query?query=$(jq -rn --arg q "$query" '$q|@uri')" 2>/dev/null \
    | jq -r '.data.result[0].value[1] // 0' 2>/dev/null || echo 0
}

kubectl -n "$ns" scale statefulset/loki --replicas=0
kubectl -n "$ns" wait pod/loki-0 --for=delete --timeout=120s
kubectl create namespace log-burst --dry-run=client -o yaml | kubectl apply -f -
kubectl -n log-burst apply -f - <<'YAML'
apiVersion: batch/v1
kind: Job
metadata: {name: burst}
spec:
  parallelism: 4
  completions: 4
  template:
    spec:
      restartPolicy: Never
      containers:
        - name: burst
          image: busybox:1.37
          command: [awk, 'BEGIN {for (i = 0; i < 75000; i++) printf "burst %06d\n", i}']
YAML
kubectl -n log-burst wait job/burst --for=condition=Complete --timeout=180s
sleep 20
kubectl -n "$ns" scale statefulset/loki --replicas=1
kubectl -n "$ns" rollout status statefulset/loki --timeout=180s

for _ in $(seq 1 48); do
  got=$(count)
  [ "$got" = "$want" ] && break
  sleep 5
done
echo "log lines of the burst in Loki: $got of $want"
kubectl delete namespace log-burst --wait=false >/dev/null
[ "$got" = "$want" ] || { echo "::error::$((want - got)) log lines of a burst are missing"; exit 1; }
