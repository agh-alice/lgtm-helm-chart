# About this fork

A fork of [promptlylabs/lgtm-helm-chart](https://github.com/promptlylabs/lgtm-helm-chart).
It carries general improvements only. Nothing here is specific to one cluster or
organization: such settings belong in the values of whoever installs the chart.

## Differences

| Change | Why |
|---|---|
| Applications can push metrics and logs over OTLP, not only traces | They were refused |
| Probe and ScrapeConfig resources are scraped | They were ignored |
| `collectors.extraExporters` | Send a copy of any signal to another destination |
| `collectors.targetAllocator.scrapeClasses` | Collectors can authenticate with their own token |
| Tempo runs from [our own image](#the-temporary-tempo-image) | Tempo 3.1.2 loses most of the service graph and some span metrics |
| Dashboards match disks and network cards of any kind of node | Panels were empty outside one cloud |
| The Azure node auto-provisioning dashboard is off by default | It is empty everywhere else |
| `lgtm.alerting.engine: prometheus` | The chart's own alert rules go to Alertmanager like all others, and silences survive a restart of Grafana |
| The memory limiter of the cluster and Faro collectors follows `resources.limits.memory` | It was fixed at 400 MiB, so a larger limit had no effect |
| An alert when a single node has no working collector | Its metrics and logs stop, and nothing else reported it |
| Every node's collector watches only its own node's pods | It kept the pods of the whole cluster in memory |
| Log bursts are delayed, not dropped | A full queue made the node collector throw lines away, those of other pods too |
| `collectors.node.logs` | Leave out, drop or mask log lines before they are stored |
| [`examples/values-kubernetes-standard.yaml`](charts/lgtm/examples/values-kubernetes-standard.yaml), and a CI job that tests it | The kube-prometheus-stack dashboards and alerts, collected by OpenTelemetry |

Each change is a separate commit, so that it can be offered to the original project.
A row disappears from this table once the change is accepted there.

## The temporary Tempo image

`groundnuty/whatever:tempo-3.1.2-fixes.1` is Tempo 3.1.2 plus two fixes from its main
branch, built from [agh-alice/tempo](https://github.com/agh-alice/tempo/tree/3.1.2-fixes).
It gets no other updates, so it should go as soon as a Tempo release has both fixes. CI
fails when the bundled Tempo chart moves past 3.1.2, as a reminder. Then:

1. Check that the new Tempo release has
   [grafana/tempo#8086](https://github.com/grafana/tempo/pull/8086) and
   [grafana/tempo#7056](https://github.com/grafana/tempo/pull/7056).
2. In `charts/lgtm/values.d/50-tempo.yaml`, remove `repository`, `tag` and their comment,
   and run `make values`.
3. Remove the reminder from `.github/workflows/standard-content.yaml` and this section.

If the new release does not have them, remove the image all the same, and set
`enable_virtual_node_label: false`.

## Keeping up with the original

Every Tuesday, [`sync-upstream.yaml`](.github/workflows/sync-upstream.yaml) merges the
original project and opens a pull request. CI installs the result on a test cluster,
once as it comes and once with the standard dashboards and alerts,
and upgrades an installation of the current version, with data in it, to the new one. Merge it when the
tests pass. The job can also be started by hand from the Actions page.

The original raises the versions of the bundled charts itself, with Renovate, so this
fork needs no dependency updates of its own.

If both sides changed the same lines, the job fails and names the files. Expect this
once when the original project accepts one of the changes above in a different form.
Then merge by hand:

```console
git fetch upstream
git merge upstream/main
make values
```

The job pushes with a deploy key for this repository only, stored as the secret
`SYNC_DEPLOY_KEY`. The chart version is the original's next patch version with a
`-fork.N` suffix.
