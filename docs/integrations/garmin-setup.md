# Garmin setup and testing

RunCloud supports two data sources, configured per server with `ACTIVITY_PROVIDERS`
(default `garmin_personal,demo`):

| Source | What the user needs | Activities are labelled |
|---|---|---|
| **Garmin Connect Personal API** (`garmin_personal`) | A Garmin account and their own Personal API key | `Garmin` |
| **Demo data** (`demo`) | Nothing | `Demo` (never mixed with real data) |

Background and the Garmin facts this relies on: [garmin-api-research.md](garmin-api-research.md).

## 1. Connect a real Garmin account (each user, in the app)

1. Sign in to RunCloud and open **Garmin** in the navigation.
2. In another tab open Garmin Connect (web) → **Settings → Personal API Key**, accept Garmin's
   terms, choose a validity (30/90/180 days or 1 year) and create the key. Garmin shows it once.
3. Paste the key into **Garmin Personal API key** and press **Connect Garmin**. RunCloud exchanges
   it for an access token to check it, then stores it **encrypted** (Fernet). It is never shown
   again, never logged and never sent to the browser.
4. The first synchronization (last 30 days of runs) starts automatically. **Sync now** fetches
   newer runs; scheduled syncs do the same in the background.

**Never** enter your Garmin password in RunCloud: it is not needed and not asked for.

**Revoking access:** press **Disconnect** (RunCloud deletes the stored key; imported runs stay)
and/or delete the key in Garmin Connect (Garmin revokes it). When a key expires or is deleted, the
next sync fails with *Reconnection required*. Create a new key and connect again.

> Garmin intends the Personal API for individuals accessing their own data, not for commercial
> multi-user services. RunCloud is a course project where every user connects their own account.
> A production service would need Garmin's business program (OAuth 2.0).

## 2. Demo data (no Garmin account)

Choose a scenario under **Try with demo data**:

| Scenario | Shows |
|---|---|
| `normal` | About 4 runs a week plus cycling/walking that are filtered out; runs without heart rate or moving time; treadmill runs, sometimes with zero distance (skipped); some runs in another time zone; a duplicate inside one response |
| `empty` | Connected account with no activities |
| `expired_credentials` | Sync fails permanently: *Reconnection required* |
| `rate_limited` | Sync is retried with backoff, then fails |
| `unavailable` | Timeouts: retried, then fails |

Demo data is deterministic per user, so repeated syncs show deduplication (0 new, all skipped).

## 3. Server configuration (operators)

| Variable (compose `.env`) | Purpose |
|---|---|
| `ACTIVITY_CREDENTIALS_ENCRYPTION_KEYS` | Fernet key(s) encrypting stored keys, comma-separated (first encrypts, all decrypt). Generate: `python3 -c "import base64,os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"` |
| `INTERNAL_SERVICE_TOKEN` | Shared secret for `/internal/...` endpoints (≥ 32 chars) |
| `ACTIVITY_PROVIDERS` | `garmin_personal`, `demo` or both |

The `.env.example` values are public development placeholders; generate your own for any shared
environment. In Azure (Milestone 8) these will come from Key Vault.

**Rotating the encryption key:** put the new key first and keep the old one second
(`NEW,OLD`), then restart the activity service and worker. New connections and reconnections are
encrypted with `NEW`; existing ones stay readable with `OLD` (synchronizations do not rewrite
them, and no bulk re-encryption job exists yet). Remove `OLD` only when no connection still uses
it: users whose credentials can no longer be decrypted see *Reconnection required*, and their
activities are unaffected.

## 4. Testing

| Test | Garmin calls | How |
|---|---|---|
| Adapter unit tests (stub following the documented contract) | none | `uv run pytest tests/unit/test_garmin_personal.py` (activity service) |
| Service DB tests (sync, retries, dedup, outbox) | none (stub/demo) | `TEST_DATABASE_URL=... uv run pytest tests/integration` |
| Stack integration tests (Kong, worker, Kafka) | none (demo) | `make test-integration` (this repository) |
| **Live Garmin test** (read-only) | **real API** | opt-in, see below |

### Opt-in live test against the real Personal API

Runs only when explicitly enabled with **your own** key. It reads activity types and the last 30
days of runs, normalizes them and prints **counts only**. Nothing is stored or written to Garmin.

```bash
cd runcloud-activity-service
RUNCLOUD_GARMIN_LIVE_TESTS=1 GARMIN_PERSONAL_API_KEY='<your key>' uv run pytest -m garmin_live -s
```

Tips: type a leading space before the command so it does not go into your shell history (bash with
`HISTCONTROL=ignorespace`), or `read -rs GARMIN_PERSONAL_API_KEY; export GARMIN_PERSONAL_API_KEY`.
Never put the key in a committed file, CI or a chat. Delete the key in Garmin Connect after
testing if you do not need it.

Status: passed against the live API on 2026-12-10 (366 days: 41 runs fetched, 40 normalized,
1 skipped). Details: [garmin-api-research.md](garmin-api-research.md#verification-status).
`GARMIN_LIVE_DAYS` (default 30, max 366) sets the window.
