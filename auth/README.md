# runcloud-auth

Validation of Microsoft Entra External ID access tokens for the RunCloud FastAPI services.

The canonical source lives here (`src/runcloud_auth`). Each service repository contains a
**synchronized copy** in `<service>/runcloud_auth/`, so each service builds on its own:

```bash
make sync-auth     # copy into all sibling service repositories
make check-auth    # fail if any copy differs (also in CI)
make test-auth     # unit tests
```

| Module | Contents |
|---|---|
| `keys.py` | `SigningKeyProvider`: OIDC metadata + JWKS download, bounded cache with TTL, rate-limited refresh for unknown `kid` (key rotation), stale-key fallback during IdP outages |
| `validator.py` | `TokenValidator`: RS256 signature, issuer (from metadata, `{tenantid}` substituted), audience, `exp`/`nbf`/`iat` with clock skew, tenant, `oid`, `idtyp`, required scopes |
| `principal.py` | `Principal`: verified identity (`tid` + `oid`), scopes, informational name/email |
| `errors.py` | `InvalidToken` (401), `InsufficientScope` (403), `IdentityProviderUnavailable` (503) |
| `fastapi.py` | `CurrentPrincipal` dependency: bearer extraction, error mapping with `WWW-Authenticate` |
| `testing.py` | **Test only**: in-memory RSA keys, signed test tokens, mock OIDC endpoints |

Design and threat notes: [docs/authentication/overview.md](../docs/authentication/overview.md).
