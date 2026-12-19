# Example dashboards

Four importable YAML files in `examples/dashboards/` show how pages and dashboards fit together. They follow the
mock-ups of `docs/architecture.md` section 7 and use only widgets that exist today. All names, addresses and hosts are
placeholders (`example.com`, `192.0.2.1`); no file holds a secret.

| File | Page and dashboard | Sources |
|---|---|---|
| `overview.yaml` | `example-overview`: source strip, problems, clock, cluster, Icinga and Tailscale summaries | clock, kubernetes, icinga, tailscale, ntp |
| `kubernetes.yaml` | `example-kubernetes`: cluster summary, nodes with meters, workloads, unhealthy pods, problems | kubernetes |
| `network.yaml` | `example-network`: UniFi summary and devices, Tailscale devices, NTP list, LibreNMS alerts, problems | unifi, tailscale, librenms, ntp |
| `quiet.yaml` | `example-quiet`: a big clock, a note, a source strip and a small problems box, for the evening | clock, kubernetes, icinga |

## Import one

1. Open **Settings > Import and export**, choose the file and press **Preview (dry run)** to see the diff.
2. Import. Pages and dashboards are named `example-*`, so nothing you have is overwritten.
3. A source in the file is created with placeholder options and no credentials. If you already have a source with
   the same id the file's version replaces its options, so change the ids first or delete the `plugins:` section
   from the file when you use your own sources (the boxes name sources by id, for example `k8s.nodes`).
4. Open **Sources** and enter each source's address and secret, or remove the sources you do not have. A box whose
   source does not exist says so.
5. Add the dashboard to a display (**Displays**), or press its page key.

From a shell: `ttywall config import examples/dashboards/overview.yaml`.

## Notes

- The grid is 24 by 12 cells, scaled to the display. The pages were laid out for 240x67 and checked to hold their
  boxes inside the grid without overlap; at 160x45 the boxes shrink and columns drop by priority as for any page.
- The POWER/ENVIRONMENT, BACKUPS and HOME ideas of architecture 7.3 wait for the plugins that feed them; build them
  from the `value`, `strip` and `ha.tiles` widgets meanwhile.
- A schedule can switch a display to `example-quiet` in the evening and back in the morning
  (`schedules:` with `set: {dashboard: example-quiet}`).
- `tests/test_examples.py` imports every file with a dry run, so the examples stay valid when options change.
