# Shipping logs to a SIEM

PerchTail writes its application log to standard output and to `LOG_DIR/perchtail.log` (`/data/logs/perchtail.log` in the Docker image), one JSON object per line, the web server's own lines (uvicorn's startup messages and access log) included. It never sends its logs anywhere itself: a collector you run (Vector, Fluent Bit, Filebeat, the container runtime's logging driver) reads them and forwards them to your SIEM. This guide covers the Elastic Common Schema format, two collector examples, and the events worth an alert.

Related guides: [configuration.md](configuration.md#logging) (the logging variables), [audit-events.md](audit-events.md) (every audit event), [monitoring.md](monitoring.md#log-events-worth-alerting-on) (operational log events).

## Choosing the format

`LOG_FORMAT` picks the field names, for both outputs:

- `json` (the default): PerchTail's own names, as in earlier versions: `event` (the event's name), `level`, `timestamp`, `request_id` inside a request, and each event's fields at the top level.
- `ecs`: the [Elastic Common Schema](https://www.elastic.co/guide/en/ecs/current/index.html) 8.11, understood by Elasticsearch, OpenSearch and most SIEMs without a parser of your own.

Any other value stops PerchTail at startup. The built-in log viewer (the system log source) shows either format.

In `ecs`, every line has:

| Field | What it holds |
|---|---|
| `@timestamp` | When, in UTC with milliseconds (`2026-12-05T10:00:00.123Z`). |
| `log.level` | `debug`, `info`, `warning`, `error` or `critical`. |
| `log.logger` | The module that wrote it (`app.audit`, `app.api.archive`, `uvicorn.error`…). |
| `message` | The event's name (`file.download`, `alert.webhook_failed`…), or a library's message. |
| `ecs.version` | The ECS version the line follows. |
| `service.name`, `service.version` | `perchtail` and the running version. |
| `http.request.id` | Inside a request: its request id, the same as the `x-request-id` response header. |
| `http.request.method`, `url.path` | Inside a request: its method and path, never the query string. |
| `error.type`, `error.message`, `error.stack_trace` | When an exception is logged. |
| `perchtail.*` | Every other field of the event, under its own name (`perchtail.source_id`, `perchtail.job_id`…); a free-text explanation is in `perchtail.detail`. |

The web server's access log (`log.logger` `uvicorn.access`, one line per request) also carries `http.request.method`, `url.path`, `http.response.status_code`, `http.version` and `source.ip`; with `json`, the same as `method`, `path`, `status_code`, `http_version` and `client_ip`. Its path never has the query string, in either format, nor does the path of the web server's WebSocket lines (`uvicorn.error`). `source.ip` there is the address of the connection, the reverse proxy's when PerchTail sits behind one; audit lines carry the client's address as PerchTail resolves it from `TRUSTED_PROXIES`.

Lines written for an audit entry are ECS events, with `event.kind`, `event.action`, `event.category`, `event.type`, `event.outcome`, `event.reason`, `user.id`, `user.name`, `source.ip`, `user_agent.original` and the target under `perchtail.target`: see [audit-events.md](audit-events.md#elastic-common-schema) for the categories of each action. They carry nothing else of the entry's details (no file path, no values before and after): the audit log itself, with its hash chain, stays the complete record, and the log line is for alerting and correlation.

An example audit line, wrapped here:

```json
{"@timestamp": "2026-12-05T10:00:00.123Z", "log": {"level": "info", "logger": "app.audit"},
 "message": "user.login_failed", "ecs": {"version": "8.11.0"},
 "service": {"name": "perchtail", "version": "1.1.0"},
 "http": {"request": {"id": "5f0c…", "method": "POST"}}, "url": {"path": "/auth/login"},
 "event": {"kind": "event", "action": "user.login_failed", "category": ["authentication"],
           "type": ["start"], "outcome": "failure", "reason": "bad_credentials"},
 "source": {"ip": "203.0.113.9"}, "user_agent": {"original": "Mozilla/5.0 …"}}
```

## Clocks

`@timestamp` comes from the PerchTail host's clock. Keep it synchronised with NTP, as the hosts of your SIEM are, or events from PerchTail and from your other systems won't line up ([hardening.md](hardening.md)).

## Vector

Reading the log file and sending each line to an Elasticsearch data stream. Point `include` at the `logs` folder of PerchTail's `/data` volume (`docker volume inspect` shows where it is on the host); Vector follows the file across PerchTail's rotations. To read the container's standard output instead, use Vector's `docker_logs` source and the same transform.

```toml
[sources.perchtail]
type = "file"
include = ["/var/lib/docker/volumes/perchtail_perchtail-data/_data/logs/perchtail.log"]

[transforms.perchtail_ecs]
type = "remap"
inputs = ["perchtail"]
source = '''
. = parse_json!(string!(.message))
'''

[sinks.siem]
type = "elasticsearch"
inputs = ["perchtail_ecs"]
endpoints = ["https://siem.example.internal:9200"]
mode = "data_stream"
data_stream.type = "logs"
data_stream.dataset = "perchtail"
data_stream.namespace = "default"
auth.strategy = "basic"
auth.user = "perchtail-shipper"
auth.password = "${SIEM_PASSWORD}"
```

## Fluent Bit

The same with Fluent Bit. The parser takes `@timestamp` as the record's time, and the `es` output writes it back as `@timestamp`.

`parsers.conf`:

```ini
[PARSER]
    Name        perchtail_ecs
    Format      json
    Time_Key    @timestamp
    Time_Format %Y-%m-%dT%H:%M:%S.%LZ
```

`fluent-bit.conf`:

```ini
[SERVICE]
    Parsers_File parsers.conf

[INPUT]
    Name    tail
    Path    /var/lib/docker/volumes/perchtail_perchtail-data/_data/logs/perchtail.log
    Parser  perchtail_ecs
    Tag     perchtail
    DB      /var/lib/fluent-bit/perchtail.db

[OUTPUT]
    Name               es
    Match              perchtail
    Host               siem.example.internal
    Port               9200
    tls                On
    tls.verify         On
    HTTP_User          perchtail-shipper
    HTTP_Passwd        ${SIEM_PASSWORD}
    Index              perchtail
    Suppress_Type_Name On
```

Both examples are starting points: check them against your collector's documentation for its version, keep the shipper's credentials out of the file (an environment variable or a secret), and verify the SIEM's certificate.

## Events worth alerting on

On the audit events (`event.action` in `ecs`, `event` in `json`):

- `user.locked_out`, and many `user.login_failed` or `user.sso_login_failed` from one `source.ip` or for one `user.name` in a few minutes;
- `access.denied`, especially repeated by one user;
- `audit.integrity_check_failed` and `audit.outbox_rejected`: the audit log was changed outside PerchTail;
- `credential_key.rotate`, `backup.restore` and `database.migrate`, run from the command line;
- `system_settings.update`: the line doesn't say which setting changed, so look the entry up on the Audit log page; those that weaken auditing or sign-in are the audit log retention, **Require MFA for local accounts** and **Audit folder listings**;
- `role.*`, `role_grant.*`, `user.update` and `access.temporary_granted`: who gained access, to check against your change requests;
- `sso_provider.*` and `monitoring_token.regenerate`.

Repeated identical failed sign-ins, lockouts and password recovery failures (the same action, username, address (IPv6 by /64) and reason within 60 seconds, or, for what a limit per client address refuses, the same action and address, whatever the username) are written to the audit log once, and SSO callback failures also share a limit of entries a minute ([audit-events.md](audit-events.md)); each attempt without an entry of its own is only a warning in the application log, with `aggregated: true`, and the next audit entry for them says how many were folded (`similar_events_folded`). In `ecs`, those warnings are the same events as the entries (the same `event.*`, `user.name` and `source.ip`, plus `perchtail.aggregated: true`, and none of the warning's other fields), and the next entry carries the count as `perchtail.similar_events_folded`. So a query such as `event.category:authentication and event.outcome:failure` finds every failed sign-in, local or SSO, one line per attempt, folded or not; to count only audit entries, leave out `perchtail.aggregated:true`. With `json`, count the lines whose `event` is the action, `aggregated` or not. See [audit-events.md](audit-events.md#elastic-common-schema).

The operational events (startup refusals, a broken audit chain, failing jobs, full scratch) are listed in [monitoring.md](monitoring.md#log-events-worth-alerting-on); in `ecs` their name is in `message`.
