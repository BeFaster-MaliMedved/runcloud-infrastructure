# Authentication and authorization design

```
Browser (MSAL React)            Kong (OSS)                      Service (FastAPI)
  │ 1. loginRedirect (PKCE) ──► Entra External ID (<sub>.ciamlogin.com) — user signs in there
  │ 2. acquireTokenSilent → access token (aud = RunCloud API, scp = RunCloud.Access)
  │ 3. GET /api/users/v1/me ──► CORS, size limit, rate limit,
  │    Authorization: Bearer …   request ID; forwards the header ──► runcloud_auth validates the
  │                                                                  token, maps tid+oid to a user
```

## Responsibilities

| Layer | Does | Does not |
|---|---|---|
| Frontend | Redirect sign-in/sign-up/sign-out, silent token renewal, adds the bearer token | Handle passwords; store tokens beyond `sessionStorage` |
| Kong OSS | CORS, 1 MB body limit, 600 requests/min per client IP, request IDs, blocks `/api/*/internal` | **Validate tokens** (the OpenID Connect plugin is Kong Enterprise only) |
| Every service | Full token validation, then authorization with the verified identity | Trust identity headers or IDs in the request body |

Because Kong does not validate tokens, **every service** validates every protected request with
the shared `runcloud_auth` package. Defence does not depend on the gateway.

## Token validation (`runcloud_auth`)

1. `Authorization: Bearer <jwt>` must be present (otherwise `401`, `WWW-Authenticate: Bearer`).
2. Header: `alg` must be `RS256` (no `none`/HMAC) and a `kid` is required.
3. Signing key: looked up by `kid` in the tenant JWKS, which comes from the configured OpenID
   Connect metadata document (`AUTH_OIDC_METADATA_URL`).
   - Keys are cached for `AUTH_JWKS_CACHE_SECONDS` (default 1 h) and the cache is bounded (50 keys).
   - An unknown `kid` triggers one refresh (key rotation), at most once per minute, so forged
     `kid`s cannot be used to flood the identity provider.
   - If the identity provider is unreachable, cached keys stay usable for up to 24 h. With no
     usable keys, the response is `503` with `Retry-After`.
4. Claims: signature, `iss` (read from the metadata; a `{tenantid}` placeholder is replaced with
   the configured tenant), `aud` (`AUTH_AUDIENCE`), `exp`/`nbf`/`iat` with 60 s clock skew, and the
   required claims `exp`, `iat`, `iss` and `aud`.
5. Tenant: `tid` must equal `AUTH_TENANT_ID`. `oid` must be present.
6. Token type: `idtyp`, when present, must be `user`. Application-only tokens are rejected.
7. Scope: `scp` must contain every scope in `AUTH_REQUIRED_SCOPES` (default `RunCloud.Access`),
   otherwise `403 insufficient_scope`.

The identity is **`tid` + `oid`**: `oid` is stable for a user across all apps in the tenant,
whereas `sub` is pairwise per application. `name` and `email` are informational and mutable,
and are never used for authorization.

## Authorization

- Every User Service endpoint acts on the caller (`/v1/me/...`): there is no endpoint that takes
  a user ID, so one user cannot address another user's profile.
- Rows are always queried with the caller's internal user ID. Someone else's unavailability period
  returns `404`, which is indistinguishable from a missing one.
- Request bodies forbid unknown fields, so identity fields (`id`, `user_id`, `object_id`, …)
  cannot be smuggled in.
- First use provisions the profile idempotently: a unique `(identity_provider, tenant_id,
  object_id)` constraint plus `INSERT … ON CONFLICT DO NOTHING`. Concurrent first requests create
  exactly one row (covered by a test with 10 parallel requests).

## Test identity provider (tests only)

`runcloud_auth.testing` generates RSA keys in memory and signs test tokens. The services use it
two ways:

- **Unit tests** go through an in-process HTTP mock transport.
- **Integration tests** use the `test-idp` container in `compose.test.yaml` (no host port).

Safeguards that keep the test keys out of normal operation:

- Services accept a non-HTTPS metadata URL only with `APP_ENV=test`, so the normal stack and
  production cannot point at `http://test-idp`.
- Production configuration names the real tenant's HTTPS metadata, whose keys the test
  provider does not have.
- `make test-integration` restores the normal configuration after the run.

## Development sign-in mode

Lets you use the app in a browser before the Entra tenant exists (`make up-devauth`):

- `compose.test.yaml` + `compose.devauth.yaml`: the test identity provider is published on
  `127.0.0.1:8099` (loopback only), the services run with `APP_ENV=test` and trust it, and the
  frontend is built with `VITE_DEV_AUTH_URL=http://localhost:8099`.
- The frontend's `DevAuthProvider` (same `AuthContext` as MSAL) shows a `/dev-sign-in` form;
  `POST /token {"username": …}` returns a signed token whose `oid` is derived from the username,
  so the same username always maps to the same profile. A red banner is always shown.
- Safeguards:
  - the frontend accepts only an `http://localhost`/`127.0.0.1` URL, and only when the page itself
    is opened on localhost;
  - the mode is ignored when `VITE_ENTRA_*` is set;
  - the test identity provider allows CORS only from local origins;
  - services outside `APP_ENV=test` refuse non-HTTPS metadata, so they never trust it.
- `make up` returns to the normal configuration and removes the test identity provider
  container (`--remove-orphans`).

Anyone who can reach the test identity provider can sign in as anyone: never expose it or deploy
these overlays.

## Known limits

- Rate limiting counts per Kong node, in memory. With several gateway replicas a shared
  (Redis) policy would be needed.
- Live Entra sign-in is verified manually (see the setup guide). It is not in CI, because CI has
  no tenant or user credentials.
- Tokens are not revocable before expiry (standard for JWT access tokens; Entra lifetimes are
  short).
