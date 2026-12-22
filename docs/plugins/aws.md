# AWS plugin (`aws`)

Shows CloudWatch alarms and, optionally, AWS Health events of one AWS account on a ttywall screen, from one region or
several (`extra_regions`).
Read-only: CloudWatch is asked with `GET ?Action=DescribeAlarms` (the Query API), and with `severity_tag` also
`GET ?Action=ListTagsForResource`. AWS Health only has an API where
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

With `severity_tag`, add `cloudwatch:ListTagsForResource` to the first statement. Leave out the second statement
when `health` is off. AWS Health needs a Business, Enterprise On-Ramp or Enterprise
support plan on the account; without one AWS answers `SubscriptionRequiredException` and the source fails with that
explanation (turn `health` off). Long-lived keys should be rotated; temporary credentials (`session_token`) expire
and the source then shows `auth failed` until they are renewed.

## Web identity (EKS IRSA and other OIDC providers)

With `sign_in: web_identity` there are no access key secrets. The plugin reads a token file and exchanges it at AWS
STS (`AssumeRoleWithWebIdentity`, a `POST` that only issues credentials) for temporary credentials, which it keeps in
memory and renews 5 minutes before they expire. `role_arn` and `web_identity_path` default to the environment
variables `AWS_ROLE_ARN` and `AWS_WEB_IDENTITY_TOKEN_FILE`. On EKS with IRSA, annotate ttywall's ServiceAccount
(chart value `serviceAccount.annotations`) and EKS sets both:

```yaml
serviceAccount:
  annotations:
    eks.amazonaws.com/role-arn: arn:aws:iam::123456789012:role/ttywall-read
```

The role needs the policy above and a trust policy for that ServiceAccount. The path is an option; the file's content
is treated as a secret: it is sent to STS only, never logged or shown, and only a file that looks like a token (a JWT)
is sent. A source added in the web interface can send it only to an AWS STS host; another `sts_endpoint` needs the
source in the configuration file (the web Test button refuses it even then). For such a source certificates are always
checked, also when `verify` is off (use `ca_file` for a private CloudWatch endpoint). The Sources page may still list
the access key secrets under "to enter": leave them empty. EKS Pod Identity (the newer agent) is not supported yet.

## Several regions

`region` plus `extra_regions` (at most 9 more). With more than one, an alarm's title ends in its region and its item
key is `alarm/<region>/<name>`, so acknowledgements and rules made while the source had one region do not carry over.
If one region cannot be read the whole poll fails (alarms never disappear silently). An `endpoint` override may
contain `{region}`. Health events are not affected (`health_regions` filters them).

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `extra_regions` | list of text |  | **More regions.** One per line: further regions whose alarms this source also reads |
| `region` * | string |  | **Region.** Region whose CloudWatch alarms are read, e.g. eu-west-1 |
| `role_arn` | string |  | **Role ARN.** Role to assume with web_identity; empty: the environment variable AWS_ROLE_ARN |
| `sign_in` | `access_key` / `web_identity` | `"access_key"` | **Sign in with.** access_key = the access key secrets below; web_identity = a role assumed with a token file (EKS IRSA and other OIDC providers) |
| `web_identity_path` | string |  | **Web identity token file.** Absolute path of the token file for web_identity; empty: the environment variable AWS_WEB_IDENTITY_TOKEN_FILE |
| `alarms` | boolean | `true` | **CloudWatch alarms.** Read alarms in ALARM state (and optionally INSUFFICIENT_DATA) |
| `alarm_severity` | list of text |  | **Alarm severity by name.** One per line: 'name-glob=severity', first match wins (e.g. prod-*=crit, *-lowprio=warn). Others use the default below |
| `alarm_default` | `ok` / `info` / `warn` / `crit` | `"crit"` | **Default alarm severity.** Severity of an alarm in ALARM state no line above matches |
| `severity_tag` | string |  | **Severity tag.** Tag key of an alarm whose value (ok, info, warn, crit) is its severity when no name line matches; empty = off. Costs one more request per alarm and needs cloudwatch:ListTagsForResource |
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
| `endpoint` | string (uri) |  | **CloudWatch endpoint.** Overrides https://monitoring.<region>.amazonaws.com (VPC endpoint, compatible server); {region} is replaced by the region *Advanced.* |
| `health_endpoint` | string (uri) |  | **Health endpoint.** Overrides https://health.<health region>.amazonaws.com *Advanced.* |
| `sts_endpoint` | string (uri) |  | **STS endpoint.** Overrides https://sts.<region>.amazonaws.com. Set in the web interface it must be an AWS STS host; any other only from the configuration file *Advanced.* |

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
example `prod-*=crit` and `*-lowprio=warn`.

`severity_tag` (off by default) names a tag key, for example `severity`: an alarm in `ALARM` state that no name line
matches takes the value of that tag (`ok`, `info`, `warn` or `crit`), else `alarm_default`. It costs one
`ListTagsForResource` request per such alarm; an answer is kept for 10 minutes and at most 100 are asked per poll (an
alarm not read yet has `alarm_default` until then).
Item keys: `alarm/<name>` (`alarm/<region>/<name>` with several regions), `health/<event arn>`. The age of an alarm is the time of its last state change; of a Health
event its start time. Facts: `alarms_alarm`, `alarms_insufficient`, `alarms_truncated` (true when more than 500
alarms of a region are in a state), `health_open`, `health_upcoming`. Text from AWS (state reasons, names) is untrusted: only
printable characters reach the screen.

## Widgets

| Widget | Shows | Options |
|---|---|---|
| `alarms` | Alarms, worst first, with the state reason and age; alarms with actions disabled are dimmed. | `max` |
| `health` | Open and upcoming Health events: severity, service and region, event type, age. | `max` |

## Request rate

Per poll, every 60 seconds by default: one `DescribeAlarms` per state (`ALARM`, plus `INSUFFICIENT_DATA` when
enabled), 100 alarms per page, at most 10 pages; with `health` one `DescribeEvents` (also paged, at most 200
events). Each further region repeats the `DescribeAlarms` requests; `severity_tag` adds the tag requests above;
web identity adds one STS request about once an hour. At this interval that is about 45,000 to 90,000 requests a month, well inside CloudWatch's free tier of API requests and its rate limit; raise `interval` when other tools use the same account's API allowance. Answers
larger than 8 MiB fail the source; XML with a DTD is refused. `Test` asks one alarm (and one page of events).

Not built (left for later): month-to-date cost against a budget (Cost Explorer charges per request), EKS Pod
Identity, `DescribeEventsForOrganization`.
