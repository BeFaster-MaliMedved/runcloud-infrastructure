# Activity Service gRPC API (internal)

Contract: [`contracts/proto/runcloud/activity/v1/activity_service.proto`](../../contracts/proto/runcloud/activity/v1/activity_service.proto)
(package `runcloud.activity.v1`, service `ActivityService`). Served by the Activity Service on
port **50051** next to its REST API, on the internal network only: Kong never routes it; locally
`make up-dev` publishes it on `127.0.0.1:50051` for debugging.

Python code is generated from the proto into each service (`runcloud_proto/`) by
`make sync-proto` (grpcio-tools 1.86.0); CI runs `./scripts/sync-proto.sh --check`, so the
generated code can never silently diverge from the contract.

## Methods

| RPC | Purpose | Limits |
|---|---|---|
| `ListActivities(user_key, from_date, to_date, page_size, page_token)` | Normalized running activities of one user, local date in `[from, to]`, ordered by start time | Range ≤ 3 × 366 days; page 1..500 (default 100); opaque keyset page token |
| `GetActivity(user_key, activity_id)` | One activity | `NOT_FOUND` if missing **or another user's** (no existence leak) |
| `GetActivitySummary(user_key, from_date, to_date)` | Count, total distance, total elapsed / moving duration, first / last date | Range ≤ 3 × 366 days. Used to verify projections |
| `ListUserKeys(page_size, page_token)` | Users with at least one activity | Service grant only; page 1..1000 (default 500) |

Field semantics are those of the REST API and the `activity.*` events (metres, seconds, s/km,
bpm); optional metrics use proto3 `optional`, so "missing" differs from `0`.

## Authentication and authorization

Every call carries metadata:

| Metadata | Required | Meaning |
|---|---|---|
| `x-service-name` + `x-service-token` | always | Caller identity: a per-caller secret (≥ 32 chars) from `GRPC_CLIENT_TOKENS` in the Activity Service (`progress-service=<secret>`), compared in constant time. Missing/wrong → `UNAUTHENTICATED` |
| `authorization: Bearer <user token>` | either this… | Delegated access: the Entra token is validated like on REST; its `tid:oid` must equal the request's `user_key`, else `PERMISSION_DENIED` |
| `x-purpose` = `backfill` \| `reconciliation` \| `verification` | …or this, with a grant | Service access for analytics recovery: only callers with `read_any_user` in `GRPC_CLIENT_GRANTS` (`progress-service=read_any_user`). Every such call is logged with caller, purpose and request id |
| `x-request-id` | recommended | Correlation id, logged by the server |

A `user_key` in the request alone is never sufficient: a valid service secret without a user
token and without a purpose is `PERMISSION_DENIED`. The server starts only when at least one
client is configured (`GRPC_ENABLED`, `GRPC_PORT`).

**Transport.** Locally the channel is plaintext on the private Compose network, protected by the
per-caller secret. On AKS (Milestone 8) the channel must be encrypted: mTLS between the pods
(service mesh or gRPC TLS credentials) and the secrets from Key Vault. This is documented, not yet
implemented.

## Errors

| Status | When |
|---|---|
| `INVALID_ARGUMENT` | Missing/invalid user key, invalid date, `from > to`, range too long, invalid page token, malformed UUID |
| `UNAUTHENTICATED` | No or wrong service credentials, invalid user token |
| `PERMISSION_DENIED` | Token of another user; service access without grant or purpose |
| `NOT_FOUND` | Activity does not exist or belongs to another user |
| `UNAVAILABLE` | Database unreachable, or token signing keys unavailable (retryable) |

## Client behaviour (Progress Service)

`app/clients/activity_grpc.py`: deadline per call (`GRPC_DEADLINE_SECONDS`, default 5 s),
bounded retries with backoff (`GRPC_MAX_RETRIES`, default 2) only for `UNAVAILABLE`,
`DEADLINE_EXCEEDED` and `RESOURCE_EXHAUSTED`; everything else fails at once. All pages of one
listing share one `x-request-id`.

## Verification

- Activity Service: `tests/integration/test_grpc.py` (real server on a random port, real
  database): pagination and range filtering, get + summary, user-key listing with the grant,
  invalid requests, caller authentication, delegated access vs. user id alone, cross-user
  `NOT_FOUND`, database outage → `UNAVAILABLE`.
- Progress Service: `tests/unit/test_activity_grpc_client.py` (in-process gRPC server):
  pagination, metadata, retries with backoff, bounded retries, no retry on permission errors,
  deadline.
- Stack: `tests/integration/test_progress.py::test_activity_grpc_api` generates the stubs from the
  proto at test time and calls the running Activity Service with the Progress Service's
  credentials; the `make test-integration` rebuild step uses gRPC for every user and verifies the
  totals with `GetActivitySummary`.

```bash
# Manual call from the host (after `make up-dev`), with grpcurl:
grpcurl -plaintext -import-path contracts/proto/runcloud/activity/v1 -proto activity_service.proto \
  -H "x-service-name: progress-service" -H "x-service-token: $PROGRESS_GRPC_TOKEN" \
  -H "x-purpose: verification" \
  -d '{"user_key":"<tid>:<oid>","from_date":{"year":2026,"month":1,"day":1},"to_date":{"year":2026,"month":12,"day":31}}' \
  127.0.0.1:50051 runcloud.activity.v1.ActivityService/GetActivitySummary
```
