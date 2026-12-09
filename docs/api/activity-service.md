# Activity Service API

Public base URL (through Kong): **`http://localhost:8000/api/activities`**. Kong strips the
prefix, so the service itself serves `/v1/...`. The full OpenAPI schema is at
`/api/activities/docs` and `/api/activities/openapi.json`.

> Path convention: as for every RunCloud service, the version follows the service prefix
> (`/api/activities/v1/activities`, not `/api/v1/activities`). This keeps one Kong route per
> service.

All `/v1` endpoints require `Authorization: Bearer <Entra access token>` with the
`RunCloud.Access` scope (401 / 403 / 503 as described in the
[authentication overview](../authentication/overview.md)). The caller is identified only by the
token. Errors use `{"error": {"code", "message", "request_id", "details"?}}`. Request bodies
reject unknown fields (422).

## Activities

| Method | Path | Description |
|---|---|---|
| GET | `/v1/activities` | Paginated list |
| GET | `/v1/activities/{id}` | One activity (404 if missing **or another user's**) |
| POST | `/v1/activities/manual` | Record a run manually → 201 |
| PATCH | `/v1/activities/{id}` | Edit a **manual** activity (409 `activity_read_only` for imported ones) |
| DELETE | `/v1/activities/{id}` | Delete a **manual** activity → 204 (409 for imported ones) |

List query parameters: `page` (≥ 1, default 1), `page_size` (1–100, default 20), `date_from`,
`date_to` (local dates, inclusive, range ≤ 3 years), `source` (`garmin`|`demo`|`manual`),
`sort_by` (`date`|`distance`|`duration`|`pace`), `order` (`asc`|`desc`, default `desc`).

```json
GET /api/activities/v1/activities?page=1&page_size=20
{
  "items": [{
    "id": "4c1f…", "source": "garmin", "external_id": "12345678901",
    "name": "Morning Run", "activity_type": "running",
    "start_time": "2026-12-01T06:30:00Z", "local_start_time": "2026-12-01T07:30:00",
    "local_date": "2026-12-01", "utc_offset_minutes": 60,
    "distance_m": 10000.0, "moving_duration_s": 3000.0, "elapsed_duration_s": 3100.0,
    "average_pace_s_per_km": 300.0, "average_heart_rate": 150, "max_heart_rate": 172,
    "elevation_gain_m": 55.5, "calories": 640.0,
    "editable": false, "created_at": "…", "updated_at": "…"
  }],
  "total": 1, "page": 1, "page_size": 20
}
```

Manual entry (`POST /v1/activities/manual`):

```json
{ "local_date": "2026-12-08", "start_time": "18:30", "utc_offset_minutes": 60,
  "distance_m": 5000, "duration_s": 1500, "name": "Lunch loop", "average_heart_rate": 145 }
```

Rules: distance 0–500 km, duration 0–48 h (elapsed), pace not faster than 2:00 /km, HR 25–250,
start not in the future (+1 h tolerance), date ≥ 1990. Pace is computed by the server. `PATCH`
accepts any subset of these fields.

## Connection

| Method | Path | Description |
|---|---|---|
| GET | `/v1/connection` | Status. Credentials are never returned |
| POST | `/v1/connection` | Connect (or replace) the data source; validates it and queues the initial sync |
| DELETE | `/v1/connection` | Disconnect: deletes the stored credentials, cancels active jobs; activities are kept → 204 |

```json
POST /api/activities/v1/connection
{ "provider": "garmin_personal", "api_key": "<the user's Personal API key>" }
// or
{ "provider": "demo", "scenario": "normal" }   // normal | empty | expired_credentials | rate_limited | unavailable

200
{ "status": "connected", "provider": "garmin_personal", "demo": false, "scenario": null,
  "connected_at": "…", "last_successful_sync_at": null, "last_sync_attempt_at": null,
  "last_error": null, "active_job_id": "9b2e…" }
```

| Status / code | When |
|---|---|
| 422 `garmin_invalid_credentials` | Garmin rejected the key (or demo scenario `invalid`) |
| 422 `validation_error` | Unknown provider, missing/short key, unknown fields |
| 503 `garmin_unavailable` | Garmin unreachable while validating (`Retry-After: 60`) |

`status`: `not_connected`, `connected`, `error` (last sync failed, transient), or
`reauthorization_required` (credentials rejected or expired: connect again).

## Synchronization

| Method | Path | Description |
|---|---|---|
| POST | `/v1/sync` | Request a manual sync → 202 `{"job": SyncJob, "created": bool}`; an active job is returned with `created: false` |
| GET | `/v1/sync/history?limit=20` | The caller's recent jobs (1–100), newest first |
| GET | `/v1/sync/{job_id}` | One job (poll this for progress) |

`POST /v1/sync` errors: 404 (nothing connected), 409 `reauthorization_required`, 429 with
`Retry-After` (less than `MANUAL_SYNC_MIN_INTERVAL_SECONDS`, default 60 s, since the last manual
sync).

```json
{ "id": "9b2e…", "provider": "demo", "sync_type": "manual", "status": "completed",
  "range_start": "2026-12-06", "range_end": "2026-12-10",
  "fetched_count": 5, "imported_count": 1, "updated_count": 0, "skipped_count": 4, "deleted_count": 0,
  "error_summary": null, "retry_count": 0, "next_attempt_at": "…",
  "started_at": "…", "finished_at": "…", "created_at": "…" }
```

`status`: `queued` → `running` → `completed` | `failed`, with `retry_pending` between retries.
`skipped_count` includes unchanged duplicates and filtered or invalid activities.
`deleted_count`: imported activities removed because the source no longer returns them.

## Internal (not routed by Kong)

| Method | Path | Auth | Description |
|---|---|---|---|
| POST | `/internal/v1/sync/scheduled` | `X-Internal-Token: <INTERNAL_SERVICE_TOKEN>` | Queue incremental syncs for every connection not requiring reauthorization → `{"queued", "already_active", "skipped"}` |

Through Kong, `/api/activities/internal/**` answers **404**. Locally, `make trigger-sync` runs
the same logic through `python -m app.cli trigger-scheduled-sync` inside the container. In Azure
a timer-triggered Function will call the endpoint over the private network (Milestone 8).

## Health

`GET /health/live`, `GET /health/ready` (database), `GET /` and `GET /v1/auth/whoami`, as in
every service.
