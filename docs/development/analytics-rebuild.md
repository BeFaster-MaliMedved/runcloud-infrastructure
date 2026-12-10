# Analytics backfill, rebuild and verification

The Progress Service's tables are derived data. They can be rebuilt at any time, for one user or
for everyone, without stopping the API. Operations run as a CLI **inside the container** (no HTTP
endpoint, so only operators with container access can trigger them):

| Command (in `runcloud-infrastructure`) | Runs |
|---|---|
| `make progress-status` | `python -m app.cli status`: worker heartbeat, lag per partition, dead letters, last rebuilds |
| `make progress-rebuild` | `python -m app.cli rebuild --all` |
| `make progress-rebuild USER_KEY=<tid>:<oid>` | `python -m app.cli rebuild --user <key>` (repeatable `--user`) |
| `make progress-verify USER_KEY=<tid>:<oid>` | `python -m app.cli verify --user <key>`: exit 1 on mismatch |
| `make progress-dead-letters` | `python -m app.cli dead-letters` |

## Rebuild from the source services (default)

1. Users: `--user`, or for `--all` the union of the Activity Service's `ListUserKeys` (gRPC) and
   the Training Plan Service's `GET /internal/v1/progress/users`.
2. Per user, outside any transaction: all activities via gRPC `ListActivities` (purpose
   `backfill`) in windows of ≤ 3 years over `REBUILD_HISTORY_YEARS` (default 10), and the plan
   snapshots via `GET /internal/v1/progress/plans?user_key=` (replayed from the training event
   store, `X-Internal-Token`).
3. Per user, **one transaction** under the same per-user lock the consumer uses:
   - upsert activities; a projection row updated by an event **newer** than the snapshot is kept;
     activities no longer at the source are tombstoned;
   - upsert plans and workouts unless the projection already has a higher plan version; workouts
     missing from the snapshot are marked removed; parked events the snapshot already contains are
     dropped and later ones applied;
   - recompute every weekly and monthly aggregate of the user; set `user_sync.last_rebuilt_at`.
4. Verification: the Activity Service's `GetActivitySummary` totals (count, distance) per window
   vs. the rebuilt projection (tolerance 0.5 m). Mismatches are reported per user.
5. Users are processed in batches (`REBUILD_USER_BATCH_SIZE`); a failing user is recorded and the
   run continues. Progress and results go to `rebuild_runs`. Rerunning is idempotent.

Output (exit code 0 only when `completed`):

```json
{"run_id": "…", "status": "completed", "users": 412, "failed": 0, "activities": 9310,
 "workouts": 5122, "mismatches": 0, "details": {"failed_users": {}, "mismatches": {}}}
```

The consumer keeps running during a rebuild: the per-user lock and the version checks make the
order irrelevant (events processed before or after a user's rebuild end in the same state).

## Replay from Kafka

`python -m app.cli rebuild --all --source kafka` empties all projections and replays the three
topics from the beginning with a temporary consumer group. Kafka retention is limited, so this
**refuses** when any partition no longer starts at offset 0 (the history is incomplete); use the
services rebuild instead. `--allow-partial` overrides it knowingly. Stop the worker first
(`docker compose stop progress-worker`) and start it afterwards; its committed offsets are
unchanged, and events it reads again are deduplicated.

## Typical recovery

| Situation | Action |
|---|---|
| A user reports missing runs, `incomplete` status | `make progress-dead-letters`, fix the cause, `make progress-rebuild USER_KEY=…` |
| Projection schema changed / tables lost | Migrate, `make progress-rebuild` |
| New Progress Service deployment with an empty database | The worker backfills from Kafka (`earliest`); then `make progress-rebuild` covers history older than the retention |
| Worker stalled | `docker compose logs progress-worker`, restart it; lag then drains |

## Local testing

```bash
# Service tests (unit + real PostgreSQL)
cd runcloud-progress-service
docker run -d --name progress-pg -e POSTGRES_PASSWORD=testpw -p 127.0.0.1:55434:5432 postgres:17-alpine
docker exec progress-pg createdb -U postgres progress_test
TEST_DATABASE_URL=postgresql+psycopg://postgres:testpw@127.0.0.1:55434/progress_test make test

# Whole stack: integration tests, then a verified rebuild of every user
cd ../runcloud-infrastructure && make test-integration
```

Routine tests need no Garmin or LLM credentials (demo/manual activities, mock plan generation).
