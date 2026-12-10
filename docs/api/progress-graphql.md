# Progress Service GraphQL API

`POST /api/progress/graphql` through Kong (`POST /graphql` on the service). Implemented with
Strawberry; the authoritative schema is committed as
[`runcloud-progress-service/schema.graphql`](../../../runcloud-progress-service/schema.graphql)
(a test fails if it drifts from the code; regenerate with `make schema` in that repository).

## Rules

| Topic | Behaviour |
|---|---|
| Authentication | `Authorization: Bearer <Entra access token>` with scope `RunCloud.Access`. Checked **before** GraphQL runs: missing/invalid token → HTTP 401 (`WWW-Authenticate`), wrong audience/scope → 401/403, identity provider unavailable → 503 |
| Identity | Always the token's `tid:oid`. No field accepts a user id |
| Operations | Queries only. No mutations, no subscriptions. `GET` and multipart are disabled |
| Ranges | `from`/`to` are ISO dates (`Date`), inclusive, `from ≤ to`, at most 731 days (`GRAPHQL_MAX_RANGE_DAYS`), years 2000–2100 |
| Pagination | `activities(limit: 1..100 = 20, offset: 0..10000)` with `total` |
| Complexity | Depth ≤ 6, aliases ≤ 15, tokens ≤ 2000 (`GRAPHQL_MAX_*`) |
| Introspection | Enabled outside `APP_ENV=prod` (override: `GRAPHQL_INTROSPECTION`); no GraphiQL page |
| Errors | Invalid input: `extensions.code = "BAD_USER_INPUT"` with a readable message. Anything unexpected is masked as `"Unexpected error."` with `extensions.code = "INTERNAL"` (details only in the server log) |
| Units | metres, seconds, seconds per km; `null` = not available (no data, nothing due) |

## Queries

| Field | Returns |
|---|---|
| `progressOverview` | `today`, `timeZone`, `hasData`, `thisWeek` / `previousWeek` (`WeeklyProgress`), `distanceChangePct`, `adherenceLast4Weeks`, `sync` |
| `weeklyProgress(from, to)` | One `WeeklyProgress` per ISO week overlapping the range (weeks without runs as zeros) |
| `monthlyProgress(from, to)` | One `MonthlyProgress` per calendar month, with `distanceChangeM/Pct` vs. the previous month |
| `paceTrend(from, to, period: WEEK \| MONTH)` | `PaceTrendPoint` per period: `averagePaceSPerKm` (null without runs), `distanceM`, `runCount`, `paceElapsedRuns` |
| `trainingAdherence(from, to)` | `AdherenceSummary`: eligible / completed / missed / manual / with activity / upcoming, `adherencePct`, distances, `definition` |
| `plannedVsActual(from, to)` | `TrainingComparison` per ISO week: planned vs. actual distance, completed as planned / different distance, missed, unplanned runs |
| `runningFrequency(from, to)` | runs, active days, average runs per week, weeks with runs, current weekly streak |
| `activities(from, to, limit, offset, minDistanceM, maxDistanceM)` | `ActivityPage` of runs, newest first, each with `paceSPerKm`, `paceBasis` and the matched planned workout type |
| `syncStatus` | Freshness: `state`, `message`, `lastProcessedAt`, `lastEventAt`, `lastRebuiltAt`, `pendingEvents`, `waitingPlanEvents`, `failedEvents`, `workerLastSeenAt` |

Formulas and definitions: [analytics projections](../architecture/analytics-projections.md).

## Examples

```bash
TOKEN=...   # an access token for the RunCloud API (see docs/authentication)
curl -s http://localhost:8000/api/progress/graphql \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"query":"query($from: Date!, $to: Date!) { weeklyProgress(from: $from, to: $to) { weekStart runCount distanceM averagePaceSPerKm paceElapsedRuns } }",
       "variables":{"from":"2026-11-02","to":"2026-11-15"}}'
```

```json
{"data": {"weeklyProgress": [
  {"weekStart": "2026-11-02", "runCount": 2, "distanceM": 15000.0, "averagePaceSPerKm": 320.0, "paceElapsedRuns": 0},
  {"weekStart": "2026-11-09", "runCount": 0, "distanceM": 0.0, "averagePaceSPerKm": null, "paceElapsedRuns": 0}
]}}
```

```graphql
query Adherence($from: Date!, $to: Date!) {
  trainingAdherence(from: $from, to: $to) {
    eligibleWorkouts completedWorkouts missedWorkouts upcomingWorkouts adherencePct definition
  }
  plannedVsActual(from: $from, to: $to) {
    weekStart plannedDistanceM actualDistanceM completedDifferentDistance unplannedRuns completionPct
  }
}
```

```json
{"data": {"trainingAdherence": {"eligibleWorkouts": 2, "completedWorkouts": 1, "missedWorkouts": 1,
  "upcomingWorkouts": 0, "adherencePct": 50.0, "definition": "Completed scheduled run workouts / ..."}, "plannedVsActual": [...]}}
```

Errors:

```json
{"data": null, "errors": [{"message": "'to' must be on or after 'from'.", "path": ["weeklyProgress"],
  "extensions": {"code": "BAD_USER_INPUT"}}]}
```

A request without a token never reaches GraphQL:

```
HTTP/1.1 401 Unauthorized
WWW-Authenticate: Bearer
{"error": {"code": "unauthorized", "message": "Authentication required: send a bearer access token.", "request_id": "…"}}
```

The examples above are the shapes asserted by the automated tests (`tests/integration/test_graphql.py`
in the service, `tests/integration/test_progress.py` here); the numbers are deterministic test
data, not real user statistics.

## Frontend client

The Progress page (`runcloud-frontend/src/api/progress.ts`) uses `graphql-request` with one typed
operation (`ProgressDashboard`) per range, the token from the existing MSAL `getAccessToken`, an
`AbortSignal` per request (a newer range cancels the previous request), a 15 s timeout, a 30 s
in-memory cache per range, refetch when the tab becomes visible, a manual Refresh, and a bounded
automatic refetch while `sync.state` is `catching_up`.
