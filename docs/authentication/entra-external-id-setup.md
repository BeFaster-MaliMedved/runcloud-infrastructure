# Microsoft Entra External ID setup (manual, one time)

RunCloud signs users in with **Microsoft Entra External ID** in an **external tenant** (the
customer-facing tenant type). These steps happen in the Microsoft Entra admin center and must be
done by a person with an Azure account; nothing here can be automated from the repositories.

> **Never** paste passwords, client secrets or tokens into chat, issues, commits or `.env.example`.
> RunCloud needs **no client secret**: the SPA is a public client (PKCE) and the services only
> *validate* tokens. The values you copy below are public identifiers.

Facts marked **(docs)** were checked against Microsoft Learn on 2026-12-09. Portal labels can
move between releases; if a label differs, search the admin center for the named feature.

## What you will create

| Item | Purpose | Value goes to |
|---|---|---|
| External tenant | Holds RunCloud's customer accounts | `AUTH_TENANT_ID` (Directory/tenant ID) |
| App registration **RunCloud API** | Defines the API and its delegated scope `RunCloud.Access` | `AUTH_API_CLIENT_ID`, part of `ENTRA_API_SCOPE` |
| App registration **RunCloud Web** | The React SPA (redirect sign-in with PKCE) | `ENTRA_SPA_CLIENT_ID` |
| User flow | Sign-up/sign-in page (email + password or email one-time passcode) | – |

## 1. Create the external tenant

1. Sign in to the [Microsoft Entra admin center](https://entra.microsoft.com) with the account
   that owns the **Azure for Students** subscription.
2. **Entra ID → Overview → Manage tenants → Create**, choose **External**, then continue. **(docs)**
3. Enter a tenant name and a **domain name** (the subdomain). The subdomain becomes the sign-in
   host `https://<subdomain>.ciamlogin.com/`. Pick the subscription and a resource group, then
   create the tenant (it can take several minutes).
4. Switch to the new tenant (settings icon → *Directories + subscriptions*).
5. Copy the **Tenant ID** (Entra ID → Overview). → `AUTH_TENANT_ID`

Notes **(docs)**: creating a tenant needs the *Tenant Creator* role. External ID requires a linked
subscription for billing, which is based on monthly active users, with a free tier (check the
current pricing page for its size). Without a subscription a 30-day trial tenant is possible.

## 2. Register the API (RunCloud API)

1. **Entra ID → App registrations → New registration**. Name: `RunCloud API`. Supported account
   types: *accounts in this organizational directory only*. No redirect URI. Register.
2. Copy the **Application (client) ID**. → `AUTH_API_CLIENT_ID` (the services' accepted `aud`).
3. **Expose an API → Application ID URI → Add**. Keep the default `api://<api-client-id>`. **(docs)**
4. **Add a scope**: name `RunCloud.Access`, *Who can consent*: **Admins only**, display name
   "Access RunCloud", description "Use RunCloud on behalf of the signed-in user", state *Enabled*.
   The full scope string is `api://<api-client-id>/RunCloud.Access`. → `ENTRA_API_SCOPE` **(docs)**
5. **Manifest**: set `"requestedAccessTokenVersion": 2` (in some manifest versions the property is
   `api.requestedAccessTokenVersion`). Save. v2 tokens carry the API client ID GUID as `aud`, which
   is what the services expect. **(docs)**
6. *Recommended*: **Token configuration → Add optional claim → Access token → `idtyp`**. The
   services reject tokens whose `idtyp` is `app` (application-only tokens); with the claim
   enabled this check is explicit rather than relying on the default. **(docs: recommended)**

## 3. Register the SPA (RunCloud Web)

1. **App registrations → New registration**. Name: `RunCloud Web`, *this directory only*.
2. **Redirect URI**: platform **Single-page application (SPA)**, URI `http://localhost:3000/`.
   Register.
   - http is allowed only for localhost. For localhost, the port is ignored when matching,
     so the Vite dev server (`http://localhost:5173/`) also works. Don't register several
     localhost URIs that differ only by port. **(docs)**
   - Add `http://127.0.0.1:3000/` only if you open the app on 127.0.0.1.
   - For Azure later, add the deployed frontend's `https://…/` URI.
3. Copy its **Application (client) ID**. → `ENTRA_SPA_CLIENT_ID`
4. **Authentication**: under the SPA platform, set the front-channel logout or *post-logout*
   redirect to the same origin if your portal version asks for it (the app sends
   `postLogoutRedirectUri = <origin>/`). Do **not** enable implicit grant: MSAL uses the auth code
   flow with PKCE.
5. **API permissions → Add a permission → My APIs → RunCloud API → Delegated →
   `RunCloud.Access`**. Then **Grant admin consent for <tenant>**. In external tenants only admins
   can consent, so without this step customers cannot sign in to the API. **(docs)**

## 4. Create the user flow

1. **Entra ID → External Identities → User flows → New user flow**. **(docs)**
2. Name it, for example `runcloud-signup-signin`. Identity provider: **Email with password**
   (or **Email one-time passcode** for passwordless). Under *user attributes*, collect
   **Display Name**. Create.
3. Open the flow → **Applications → Add application** → select **RunCloud Web**. **(docs)**
   Without this step the SPA has no sign-up page.

## 5. Find the OpenID Connect metadata URL (verify it!)

The services download the tenant's OpenID Connect metadata to learn the token **issuer** and the
**signing keys (JWKS)**. Microsoft's documentation does not state the External ID metadata URL
and issuer format clearly enough to hard-code them, so RunCloud reads the URL from your
configuration and takes the issuer from the metadata itself.

1. **App registrations → RunCloud API → Overview → Endpoints**. Copy **OpenID Connect metadata
   document**. It is expected to look like
   `https://<subdomain>.ciamlogin.com/<tenant-id>/v2.0/.well-known/openid-configuration`.
2. Check it from a terminal and look at `issuer` and `jwks_uri`:

   ```bash
   curl -s "<metadata-url>" | python3 -m json.tool | grep -E '"(issuer|jwks_uri)"'
   ```

   The issuer should contain your tenant ID (or the literal `{tenantid}` placeholder, which the
   services replace with `AUTH_TENANT_ID`). → `AUTH_OIDC_METADATA_URL`

## 6. Configure RunCloud

In `runcloud-infrastructure/.env` (never committed):

```dotenv
AUTH_TENANT_ID=<tenant id>
AUTH_OIDC_METADATA_URL=<metadata url from step 5>
AUTH_API_CLIENT_ID=<RunCloud API client id>
ENTRA_SPA_CLIENT_ID=<RunCloud Web client id>
ENTRA_AUTHORITY=https://<subdomain>.ciamlogin.com/
ENTRA_API_SCOPE=api://<RunCloud API client id>/RunCloud.Access
```

The authority has no tenant path and needs no `knownAuthorities` (needed only for a custom
domain). **(docs)** Then rebuild, because the frontend values are baked in at build time:

```bash
make up            # docker compose up --build -d
```

## 7. Manual end-to-end check

Live tenant tests are **not** part of the automated suites; record the results yourself.

1. Open http://localhost:3000 → **Create a free account**. The Entra-hosted page opens;
   sign up with an email you control and complete the verification code.
2. You return to RunCloud and land on **onboarding**. Fill it in or skip it.
3. **Settings**: change the display name; reload the page to check it was saved.
4. **Availability**: add a period with the date pickers, then edit and delete it.
5. **Sign out**, then **Sign in** again: the onboarding is not shown a second time.
6. Optional: decode an access token (browser dev tools → Network → a `/api/users/v1/me` request →
   `Authorization` header) with a local JWT decoder and check `aud` = API client ID,
   `scp` contains `RunCloud.Access`, and `tid` = your tenant.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| Frontend says *Sign-in is not configured* | One of `ENTRA_*` was empty at build time. Set it and run `make up` (rebuild) |
| `AADSTS50011` redirect URI mismatch | The SPA redirect URI is missing, or was registered under the *Web* platform instead of *SPA* |
| `AADSTS65001` consent required | Admin consent was not granted for `RunCloud.Access` (step 3.5) |
| Sign-up link missing | The SPA was not added to the user flow (step 4.3) |
| API answers `503` *temporarily unavailable* | Services cannot fetch the metadata/JWKS: wrong `AUTH_OIDC_METADATA_URL`, or no network |
| API answers `401` *audience* | `AUTH_API_CLIENT_ID` is wrong, or the manifest still issues v1 tokens (`requestedAccessTokenVersion`) |
| API answers `401` *issuer* | The metadata URL belongs to a different tenant than the token |
| API answers `403` *insufficient_scope* | The token lacks `RunCloud.Access`: check `ENTRA_API_SCOPE` and the API permission |
