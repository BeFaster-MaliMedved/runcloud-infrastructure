# Garmin API research (Milestone 3)

Researched 2026-12-09 and used to design the Activity Service integration. **Only facts stated in
Garmin's official material are used.** Where Garmin documents nothing, this page says so; the
code does not guess.

## Sources (official only)

| Source | What it gave us |
|---|---|
| developer.garmin.com/gc-developer-program/overview | The Connect Developer Program tiers (Personal, Starter, Enterprise) |
| developer.garmin.com/gc-developer-program/personal/personal-faq | How a Personal API key is created, its lifetime, intended use |
| developer.garmin.com/gc-developer-program/personal/personal-api (Swagger UI) | The OpenAPI specification of the Personal API (endpoints, parameters, response schemas). It renders client-side; the spec was read from the page's own JavaScript bundle |
| github.com/garmin/connect-personal-api-python (Apache-2.0, `garmin` organization) | Garmin's reference client: token exchange, header format, token caching, default timeout |

Unofficial Garmin Connect libraries, scraped web endpoints and browser automation were **not**
used or evaluated, as the project rules require.

## Options

| Option | Who it is for | Auth | Data access | Fit for RunCloud |
|---|---|---|---|---|
| **Personal API** | An individual Garmin user accessing **their own** data | A Personal API key the user creates in Garmin Connect, exchanged for a 24 h access token | Pull (REST) | **Chosen.** Available now, no approval step documented, each user brings their own key |
| Starter tier (business) | Companies building apps for many users | OAuth 2.0 PKCE per user | Push only; historical data not included | Needs an application to Garmin; push needs a public HTTPS endpoint |
| Enterprise tier (business) | Large commercial integrations | OAuth 2.0 PKCE per user | Push or ping/pull, ≥ 1 month history | Commercial agreement; out of scope |

### Terms: what the Personal API is and is not for

Garmin's FAQ says the Personal API is *"intended for individual Garmin users who want programmatic
access to their own data. It is not intended for commercial applications serving multiple end
users."* RunCloud complies as a course and demo project:

- each user creates **their own** key and connects **their own** account. RunCloud never holds a
  shared key or reads anyone else's data;
- RunCloud is not a commercial service. A real multi-user product would have to move to the
  Starter or Enterprise tier with OAuth 2.0 PKCE. The adapter interface
  (`app/providers/base.py`) is designed so that a new adapter is the only change.

## Personal API facts used by the adapter

### Getting a key (done by the user, in Garmin Connect)

- Garmin Connect web → **Settings → Personal API Key**
  (`https://connect.garmin.com/app/settings/personalApiToken`).
- The user accepts the terms and chooses an expiry: **30, 90 or 180 days, or 1 year**.
- The key is shown **once**. Garmin emails a reminder about a week before it expires.
- Deleting the key in Garmin Connect revokes it and every access token issued from it.
- RunCloud never asks for the user's **Garmin password**.

### Authentication

```
POST https://personal.connectapi.garmin.com/personalapitoken-service/personal-api/personal-api-key/token
Authorization: ApiKey <personal API key>
Accept: */*
(no body)
→ 200, body = the access token (a JWT, as plain text)
```

- The access token is valid for **24 hours** or until the key expires (whichever comes first).
  Expiry is the JWT's `exp` claim.
- There are **no refresh tokens**: a new access token is requested with the key. Garmin's
  reference client renews when less than 1 hour is left; RunCloud uses the same margin.
- Data requests send `Authorization: Bearer <access token>`.
- Base URL `https://personal.connectapi.garmin.com` (China: `personal.connectapi.garmin.cn`).

### Endpoints used

| Endpoint | Purpose | Notes |
|---|---|---|
| `GET /activitylist-service/activities/search/activities` | List activities | `start` (offset, default 0), `limit` (default 99), `startDate`/`endDate` (`YYYY-MM-DD`, inclusive, by **local** start date), `activityType` (parent type key, e.g. `running`), `activitySubType`, `sortOrder` (`asc`/`desc`), `sortBy`, `excludeChildren` (default true). Returns an array of `SummarizedActivityDTO` (empty array if none). 400 invalid type, 401, 403, 500 |
| `GET /activity-service/activity/activityTypes/simple` | Activity type tree | `[{key, parent}]`; `parent` is null for parent types. Used to find every subtype of `running` |
| `GET /activity-service/activity/{activityId}` | One activity | `ActivitySummaryDTO`; 404 if not found. Implemented in the adapter, not needed by the sync |

Also documented but **not used**: user profile settings, activity file download (ZIP, FIT/GPX).

### `SummarizedActivityDTO` fields used

| Field | Meaning / unit | RunCloud field |
|---|---|---|
| `activityId` (int64) | Garmin activity ID | `external_id` (dedup key) |
| `activityName` | Free text | `name` (max 200 chars) |
| `activityType.typeKey` | e.g. `running`, `trail_running`, `treadmill_running`, `cycling` | `activity_type`, used for filtering |
| `startTimeGMT` | `"yyyy-MM-dd HH:mm:ss"`, UTC | `start_time` |
| `startTimeLocal` | Same format, the athlete's local time, **no offset** | `local_start_time`, `local_date`; the offset is derived as local − GMT |
| `beginTimestamp` | ms since epoch | fallback when `startTimeGMT` is missing |
| `distance` | metres | `distance_m` |
| `movingDuration` | seconds | `moving_duration_s` |
| `elapsedDuration`, `duration` | seconds | `elapsed_duration_s` (elapsed, else duration) |
| `averageHR`, `maxHR` | bpm | heart rates (dropped if outside 25–250) |
| `elevationGain` | metres | `elevation_gain_m` |
| `calories` | kcal | `calories` |

The summary has **no time-zone ID** and no device ID; RunCloud keeps the UTC offset at the start
of the activity.

## What Garmin does not document (and how RunCloud handles it)

| Unknown | Handling |
|---|---|
| **Rate limits.** No limits and no 429 responses are documented | 429 is handled defensively anyway: `Retry-After` honoured, bounded exponential backoff, then the job is retried later |
| Webhooks or push for the Personal API | Not available (push exists only for business tiers): RunCloud polls (manual and scheduled syncs) |
| A key-revocation endpoint | None: "disconnect" deletes RunCloud's stored key; the user deletes the key in Garmin Connect to revoke it |
| Maximum `limit` per page | Not stated (default 99): RunCloud requests 100 and stops when a page is shorter (more than 50 pages for one range is treated as an error, so a partial result never looks complete) |
| A "deleted activities" feed | None: after a complete fetch of a range, stored activities missing from it are treated as deleted (unless the answer was completely empty) |
| Garmin account ID for the key | Not exposed by the endpoints used: `external_account_id` stays empty |

## Verification status

- The adapter is tested against a **stub that implements exactly the documented contract**
  (token exchange, headers, pagination, 401/403/429/5xx, timeouts, malformed data).
- **Verified against the live Personal API on 2026-12-10** with the opt-in live test
  (`runcloud-activity-service/tests/garmin_live`, see [garmin-setup.md](garmin-setup.md)), using
  the project owner's own key:
  - the key → access-token exchange works with the documented header, and the response is a JWT
    whose `exp` is readable;
  - `activityTypes/simple` returned 10 running type keys (`running` and its subtypes);
  - activity search over 366 days returned 41 running activities. 40 were normalized, and 1 was
    skipped as implausible (pace faster than 2:00 /km).
- **Not verified live:** Garmin's behaviour under rate limiting (none occurred, and none is
  documented), token renewal after 24 h, results with more than one page (the 41 activities fit
  in one page of 100), and the full in-app flow with a real key. That flow uses the same adapter
  and is tested end to end with the demo source and the stub.
