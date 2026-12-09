"""TEST-ONLY OpenID Connect provider for the Compose integration tests (compose.test.yaml).

Serves OIDC metadata and a JWKS backed by keys generated in memory at start-up, and issues
signed access tokens on request so the integration tests can call the services through Kong
exactly like the browser does with a real Microsoft Entra External ID token.

It runs only inside the Compose network with the `compose.test.yaml` overlay, which also
switches the services to APP_ENV=test (the only mode in which they accept a non-HTTPS metadata
URL). It publishes no host port. Never use it outside automated tests.

  GET  /.well-known/openid-configuration
  GET  /discovery/v2.0/keys
  POST /token        {"object_id": "...", "scopes": [...], "expires_in": 600, "claims": {...}}
                     or {"username": "ana"}: a stable object ID derived from the username
                     (used by the frontend's development sign-in mode, compose.devauth.yaml)
  POST /rotate       new signing key (old ones are retired)

Browsers may call it from local origins only (CORS: localhost / 127.0.0.1).
"""

from __future__ import annotations

import json
import os
import re
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from runcloud_auth.testing import TEST_SCOPE, TestIdentityProvider

BASE_URL = os.environ.get("TEST_IDP_BASE_URL", "http://test-idp:8080")
PROVIDER = TestIdentityProvider(metadata_url=f"{BASE_URL}/.well-known/openid-configuration")
LOCAL_ORIGIN = re.compile(r"^http://(localhost|127\.0\.0\.1)(:\d+)?$")
# Fixed namespace: the same username always maps to the same object ID (and RunCloud profile).
USERNAME_NAMESPACE = uuid.UUID("5b0c6a52-3f7e-4f0e-9d55-2f6f1c1d0e11")


def object_id_for(username: str) -> str:
    return str(uuid.uuid5(USERNAME_NAMESPACE, username.strip().lower()))


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/.well-known/openid-configuration":
            self._json(PROVIDER.metadata())
        elif self.path == "/discovery/v2.0/keys":
            self._json(PROVIDER.jwks())
        elif self.path == "/health":
            self._json({"status": "ok"})
        else:
            self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body: dict[str, Any] = json.loads(self.rfile.read(length) or b"{}")
        if self.path == "/token":
            object_id = body.get("object_id")
            if not object_id and body.get("username"):
                object_id = object_id_for(str(body["username"]))
            token = PROVIDER.issue_token(
                object_id=object_id,
                scopes=body.get("scopes", [TEST_SCOPE]),
                expires_in=int(body.get("expires_in", 600)),
                extra_claims=body.get("claims"),
            )
            self._json({"access_token": token, "token_type": "Bearer", "object_id": object_id})
        elif self.path == "/rotate":
            self._json({"kid": PROVIDER.rotate_key(retire_old=True)})
        else:
            self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)

    def do_OPTIONS(self) -> None:
        self.send_response(HTTPStatus.NO_CONTENT)
        self._cors()
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _cors(self) -> None:
        origin = self.headers.get("Origin", "")
        if LOCAL_ORIGIN.match(origin):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")

    def _json(self, payload: Any, status: HTTPStatus = HTTPStatus.OK) -> None:
        data = json.dumps(payload).encode()
        self.send_response(status)
        self._cors()
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: Any) -> None:
        print(f"test-idp: {format % args}", flush=True)


if __name__ == "__main__":
    print(f"TEST-ONLY identity provider, issuer {PROVIDER.issuer}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
