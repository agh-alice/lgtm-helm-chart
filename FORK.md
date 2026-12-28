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
| `enable_virtual_node_label` is off in Tempo | With it on, Tempo 3.1.2 rebuilds the service graph every 10 seconds and loses data |
| Dashboards match disks and network cards of any kind of node | Panels were empty outside one cloud |
| The Azure node auto-provisioning dashboard is off by default | It is empty everywhere else |
| [`examples/values-kubernetes-standard.yaml`](charts/lgtm/examples/values-kubernetes-standard.yaml), and a CI job that tests it | The kube-prometheus-stack dashboards and alerts, collected by OpenTelemetry |

Each change is a separate commit, so that it can be offered to the original project.
A row disappears from this table once the change is accepted there.

## Keeping up with the original

Every Tuesday, [`sync-upstream.yaml`](.github/workflows/sync-upstream.yaml) merges the
original project and opens a pull request. CI installs the result on a test cluster,
once as it comes and once with the standard dashboards and alerts. Merge it when the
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
