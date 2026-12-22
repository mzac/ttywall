# AWS plugin (`aws`)

Shows CloudWatch alarms and, optionally, AWS Health events of one AWS account on a ttywall screen. One source per
region (add a second source for a second region); the Health events of the whole account come with any one of them.
Read-only: CloudWatch is asked with `GET ?Action=DescribeAlarms` (the Query API). AWS Health only has an API where
every call is a `POST`, so the plugin sends a `POST`, but only for the target `AWSHealth_20160804.DescribeEvents`
(a read); any other target is refused inside the plugin. ttywall never changes an alarm, never sets an alarm state,
never disables actions and never acknowledges anything in AWS.

Requests are signed with AWS Signature Version 4, implemented with the Python standard library (no `boto3`, the
image stays small). The access key is only used to compute the signature.

## The account to create

Create a **dedicated IAM user** with an access key (or a role whose temporary credentials you put in with the
`session_token` secret) and only these read actions:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "TtywallReadAlarms",
      "Effect": "Allow",
      "Action": ["cloudwatch:DescribeAlarms"],
      "Resource": "*"
    },
    {
      "Sid": "TtywallReadHealth",
      "Effect": "Allow",
      "Action": ["health:DescribeEvents"],
      "Resource": "*"
    }
  ]
}
```

Leave out the second statement when `health` is off. AWS Health needs a Business, Enterprise On-Ramp or Enterprise
support plan on the account; without one AWS answers `SubscriptionRequiredException` and the source fails with that
explanation (turn `health` off). Long-lived keys should be rotated; temporary credentials (`session_token`) expire
and the source then shows `auth failed` until they are renewed.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `region` * | string |  | **Region.** Region whose CloudWatch alarms are read, e.g. eu-west-1 |
| `alarms` | boolean | `true` | **CloudWatch alarms.** Read alarms in ALARM state (and optionally INSUFFICIENT_DATA) |
| `alarm_severity` | list of text |  | **Alarm severity by name.** One per line: 'name-glob=severity', first match wins (e.g. prod-*=crit, *-lowprio=warn). Others use the default below |
| `alarm_default` | `ok` / `info` / `warn` / `crit` | `"crit"` | **Default alarm severity.** Severity of an alarm in ALARM state no line above matches |
| `insufficient_data` | `off` / `unknown` / `info` / `warn` | `"off"` | **INSUFFICIENT_DATA alarms.** off = not shown; otherwise the severity they get |
| `name_prefix` | string |  | **Alarm name prefix.** Only alarms whose name starts with this *Advanced.* |
| `health` | boolean | `false` | **AWS Health events.** Open and upcoming events of this account (needs a Business, Enterprise On-Ramp or Enterprise support plan: AWS answers SubscriptionRequiredException otherwise) |
| `health_regions` | list of text |  | **Health regions.** Only events of these regions (use 'global' for global events); empty = all *Advanced.* |
| `health_severity` | group |  | **Health severity.** What each AWS Health event category means here *Advanced.* |
| `health_severity.issue` | `ok` / `info` / `warn` / `crit` | `"warn"` | **issue.** |
| `health_severity.investigation` | `ok` / `info` / `warn` / `crit` | `"warn"` | **investigation.** |
| `health_severity.scheduledChange` | `ok` / `info` / `warn` / `crit` | `"info"` | **scheduledChange.** |
| `health_severity.accountNotification` | `ok` / `info` / `warn` / `crit` | `"info"` | **accountNotification.** |
| `health_region` | string | `"us-east-1"` | **Health endpoint region.** us-east-1 (default) or us-east-2: where the global Health endpoint lives *Advanced.* |
| `endpoint` | string (uri) |  | **CloudWatch endpoint.** Overrides https://monitoring.<region>.amazonaws.com (VPC endpoint, compatible server) *Advanced.* |
| `health_endpoint` | string (uri) |  | **Health endpoint.** Overrides https://health.<health region>.amazonaws.com *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `access_key_id` | Access key ID of an IAM user or role with the read-only policy of docs/plugins/aws.md | `access_key_id_file: /path` or `access_key_id_env: VARIABLE` |
| `secret_access_key` | Secret access key belonging to the access key ID | `secret_access_key_file: /path` or `secret_access_key_env: VARIABLE` |
| `session_token` | Session token, only for temporary credentials (STS) | `session_token_file: /path` or `session_token_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

| Object | Condition | Severity |
|---|---|---|
| Alarm | state `ALARM` (metric and composite alarms) | `alarm_severity` first matching name glob, else `alarm_default` (crit) |
| Alarm | state `INSUFFICIENT_DATA` | only with `insufficient_data` other than `off`: that severity |
| Alarm | actions disabled in CloudWatch | same severity, shown as acknowledged (it does not page anyone either) |
| Health event | status `open` or `upcoming` | `health_severity` by category: issue and investigation warn, scheduledChange and accountNotification info |

Alarms in state `OK` have no item. Names are matched case-insensitively against the globs, first line wins, for
example `prod-*=crit` and `*-lowprio=warn`. Tag based mapping is not built: it would need one extra request per alarm.
Item keys: `alarm/<name>`, `health/<event arn>`. The age of an alarm is the time of its last state change; of a Health
event its start time. Facts: `alarms_alarm`, `alarms_insufficient`, `alarms_truncated` (true when more than 500
alarms are in a state), `health_open`, `health_upcoming`. Text from AWS (state reasons, names) is untrusted: only
printable characters reach the screen.

## Widgets

| Widget | Shows | Options |
|---|---|---|
| `alarms` | Alarms, worst first, with the state reason and age; alarms with actions disabled are dimmed. | `max` |
| `health` | Open and upcoming Health events: severity, service and region, event type, age. | `max` |

## Request rate

Per poll, every 60 seconds by default: one `DescribeAlarms` per state (`ALARM`, plus `INSUFFICIENT_DATA` when
enabled), 100 alarms per page, at most 10 pages; with `health` one `DescribeEvents` (also paged, at most 200
events). At this interval that is about 45,000 to 90,000 requests a month, well inside CloudWatch's free tier of API requests and its rate limit; raise `interval` when other tools use the same account's API allowance. Answers
larger than 8 MiB fail the source; XML with a DTD is refused. `Test` asks one alarm (and one page of events).

Not built (left for later): month-to-date cost against a budget (Cost Explorer charges per request), credentials
from the pod's IRSA web identity, `DescribeEventsForOrganization`, several regions in one source.
