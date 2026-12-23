# Azure DevOps plugin (`azure_devops`)

Shows the work items of Azure DevOps (one queue per WIQL query) and the latest build of chosen pipelines, next to the
monitoring sources. Works with Azure DevOps Services (`dev.azure.com`) and Azure DevOps Server. Read-only. Built on the
shared ticketing base of the [`github`](github.md) plugin: the same widgets, privacy modes and severity mapping. Not yet
tested against a real Azure DevOps.

The only requests are:

| Request | What for |
|---|---|
| `POST <url>/<project>/_apis/wit/wiql` | runs a queue's `SELECT` query. This is how the API takes a query; it changes nothing |
| `GET <url>/_apis/wit/workitems` | the fields of the found work items, 200 ids per request |
| `GET <url>/<project>/_apis/build/builds` | the latest finished build of one pipeline |

The plugin checks every request against this list before sending it, and follows no redirect.

## The account and token to create

A **personal access token** (User settings > Personal access tokens), of an account that only needs to read the
projects shown, with exactly these scopes:

- **Work Items (Read)** (`vso.work`) for queues,
- **Build (Read)** (`vso.build`) for builds, only if you use them.

Give it as the secret `token`. It is sent as HTTP Basic authentication with an empty user name, to the configured `url`
only. Note the expiry date: an expired token shows as `auth failed`.

Personal access tokens or Microsoft Entra (checked in Microsoft's documentation, December 2026):

- Microsoft recommends Microsoft Entra tokens over PATs for applications, and an organization-scoped PAT with minimal
  scopes and a short lifetime where Entra is not supported.
- **Global** PATs ("All accessible organizations") of Azure DevOps Services stop working on **27 January 2027**. Select
  **one organization** when you create the token.
- This plugin supports PATs only. Entra access tokens live about an hour, so pasting one does not work, and the plugin
  does not sign in as a service principal.
- Azure DevOps Server is not part of the global PAT retirement. PAT authentication does not work there when IIS Basic
  Authentication is enabled; keep it disabled.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Organization URL.** https://dev.azure.com/example-org, or for Azure DevOps Server the collection, e.g. https://tfs.example.com/tfs/DefaultCollection |
| `project` * | string |  | **Project.** The project the queries and builds run in (a queue or builds line may name another) |
| `queues` | list of text |  | **Queues.** One per line: name / options / WIQL, e.g. bugs / title=Bugs / SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject] = @project AND [System.State] <> 'Closed'. Options: title project max (1-100) warn crit oldest=4h show=ids/titles/counts count_only=yes |
| `builds` | list of text |  | **Builds.** One per line: [project/]definition-id [branch]. The latest finished build of that pipeline (no branch: of any branch) |
| `show` | `ids` / `titles` / `counts` | `"ids"` | **What to show.** ids: id, priority, age; titles adds the title; counts: only per queue |
| `acked_when` | `assigned` / `never` | `"assigned"` | **Counts as acknowledged.** assigned: a ticket somebody is assigned to does not flash *Advanced.* |
| `unassigned_after` | string |  | **Unassigned too long after.** e.g. 4h or 1d; empty: off *Advanced.* |
| `show_assignee` | boolean | `false` | **Show the assignee.** *Advanced.* |
| `priority_field` | string | `"Microsoft.VSTS.Common.Priority"` | **Priority field.** Reference name, e.g. Microsoft.VSTS.Common.Severity *Advanced.* |
| `priority_map` | list of text |  | **Priority values.** One per line: value = p1 (p1 to p5); adds to the defaults (1 to 4 = p1 to p4, the same for the Severity values) *Advanced.* |
| `in_progress_states` | list of text |  | **In-progress states.** One per line (case-insensitive); empty: In Progress, Doing, Committed *Advanced.* |
| `api_version` | `7.1` / `7.0` / `6.0` | `"7.1"` | **REST API version.** 7.1: Services and Server 2022.1; 7.0: Server 2022; 6.0: Server 2020 *Advanced.* |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.p1` | `ok` / `info` / `warn` / `crit` | `"crit"` | **priority p1.** |
| `severity.p2` | `ok` / `info` / `warn` / `crit` | `"warn"` | **priority p2.** |
| `severity.unassigned_long` | `ok` / `info` / `warn` / `crit` | `"warn"` | **unassigned for too long.** |
| `severity.ci_failed` | `ok` / `info` / `warn` / `crit` | `"warn"` | **build failed.** |
| `severity.ci_partial` | `ok` / `info` / `warn` / `crit` | `"warn"` | **build partly succeeded.** |
| `severity.ci_cancelled` | `ok` / `info` / `warn` / `crit` | `"info"` | **build cancelled.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | Personal access token with only Work Items (Read), and Build (Read) for builds | `token_file: /path` or `token_env: VARIABLE` |
<!-- END GENERATED:options -->

`url` is the organization (`https://dev.azure.com/example-org`) or, for Azure DevOps Server, the collection
(`https://tfs.example.com/tfs/DefaultCollection`).

The plugin uses REST API version **7.1** by default: Azure DevOps Services and Server 2022.1. The current version is 7.2,
which the plugin does not need. For Server 2022 set `api_version: "7.0"`, for Server 2020 `"6.0"`.

## Queues

One line per queue: `name | options | WIQL`. The statement must start with `SELECT` and read `FROM WorkItems` (flat
queries; `WorkItemLinks` is not supported). It is sent as it is, as the query of the WIQL endpoint only.

```
bugs | title=Bugs warn=20 oldest=2d | SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject] = @project AND [System.WorkItemType] = 'Bug' AND [System.State] <> 'Closed'
p1   | title=P1                     | SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject] = @project AND [System.State] <> 'Closed' AND [Microsoft.VSTS.Common.Priority] = 1
```

- **Exclude finished work items in the query** (`[System.State] <> 'Closed'`; other processes use `Done` or `Removed`).
  The plugin lists whatever the query finds.
- Without `[System.TeamProject] = @project` a query finds work items of **every project** of the organization.
- The line options are `title`, `project` (instead of the instance's; quote a name with spaces:
  `project="Web Shop"`), `max` (1 to 100), `warn`, `crit`, `oldest`, `show`, `count_only`.
- At most 1000 work items are read per queue: the open count stops at 1000, so narrow a longer query. Of those read,
  the `max` most severe (then oldest) are listed.

## Builds

One line per pipeline: `[project/]definition-id [branch]`, e.g. `42 main` or `Web Shop/7`. The definition id is the
number in the pipeline's address (`...definitionId=42`). Shown is the latest **finished** build; a running one does not
hide it. Without a branch it is the latest of any branch, pull request builds included, so give the branch for a
pipeline that also validates pull requests.

## Priority and state

The priority comes from `Microsoft.VSTS.Common.Priority` (1 to 4 = p1 to p4). Set `priority_field` to
`Microsoft.VSTS.Common.Severity` to use the severity of bugs instead (`1 - Critical` to `4 - Low` = p1 to p4).
`priority_map` (lines `value = p1`) covers other values. A work item in one of `in_progress_states` (default
`In Progress`, `Doing`, `Committed`) has the state `in_progress`. `Active` is not in the default list because in the
Agile process a new bug is already `Active`. Assigned and in-progress items count as acknowledged upstream (they do not
flash) unless `acked_when` is `never`.

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| Work item with priority p1 | crit (`p1`) |
| Work item with priority p2 | warn (`p2`) |
| Other work items | info |
| Unassigned longer than `unassigned_after` | warn (`unassigned_long`) |
| Queue open count at `warn=` / `crit=`, or oldest unassigned item past `oldest=` | warn / crit |
| Latest build failed | warn (`ci_failed`) |
| Latest build partly succeeded | warn (`ci_partial`) |
| Latest build cancelled | info (`ci_cancelled`) |
| A refused query (400), search (403) or unknown project (404) | that queue or build is unknown, the others keep working |
| Token rejected (401, or the sign-in page) | `auth failed`, not retried quickly |
| Rate limit (429) | not an error: the last picture stays (fact `rate_limited`) for 3 intervals, then the source fails |

Azure DevOps also answers `401` when the token lacks a scope, so a token without Build (Read) fails the whole source as
soon as a `builds` line is configured.

## Privacy

`show: ids` (default) keeps only the id, priority, state, age and project, and does not ask for the title; `titles` adds
it, cut to 80 characters; `counts` creates no ticket items. Descriptions and comments are never asked for. Azure DevOps
answers the whole identity (name and sign-in address) when the assignee field is asked for, which is needed to know
whether an item is assigned; only the display name is kept, and only with `show_assignee`. The build list also carries
who requested a build; the plugin drops it. Pipeline names and branch names are shown in every mode.

## Widgets

`tickets`, `queues`, `tiles`, `runs` (the builds; its repository column shows the project) and `problems`, the same as
for [`github`](github.md#widgets). All render from 40x8.

## Request rate

Per poll (default every 60 seconds): for each queue one WIQL query and one work item read per 200 found (none for
`count_only`; at most 6 requests per queue), and one request per `builds` line. Azure DevOps limits by consumed
throughput units over five minutes, not by requests; the plugin waits when it sends `Retry-After`, also on a good answer.
Test runs every query for one row and reads every build line.

## Sources

[Query by WIQL](https://learn.microsoft.com/en-us/rest/api/azure/devops/wit/wiql/query-by-wiql),
[work items list](https://learn.microsoft.com/en-us/rest/api/azure/devops/wit/work-items/list),
[builds list](https://learn.microsoft.com/en-us/rest/api/azure/devops/build/builds/list),
[API versions and Server versions](https://learn.microsoft.com/en-us/rest/api/azure/devops/),
[personal access tokens](https://learn.microsoft.com/en-us/azure/devops/organizations/accounts/use-personal-access-tokens-to-authenticate),
[retirement of global PATs](https://devblogs.microsoft.com/devops/retirement-of-global-personal-access-tokens-in-azure-devops/),
[rate limits](https://learn.microsoft.com/en-us/azure/devops/integrate/concepts/rate-limits).
