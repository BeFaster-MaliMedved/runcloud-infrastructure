"""Token validation against a test-only identity provider (mocked HTTP, real cryptography)."""

from __future__ import annotations

import time

import httpx
import pytest

from runcloud_auth import (
    IdentityProviderUnavailable,
    InsufficientScope,
    InvalidToken,
    SigningKeyProvider,
    TokenValidator,
    TokenValidatorSettings,
)
from runcloud_auth.testing import TEST_SCOPE, TestIdentityProvider, generate_untrusted_key


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def idp() -> TestIdentityProvider:
    return TestIdentityProvider()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def validator(idp: TestIdentityProvider, clock: FakeClock) -> TokenValidator:
    provider = SigningKeyProvider(
        idp.metadata_url,
        http_client=httpx.Client(transport=idp.transport()),
        cache_ttl_seconds=3600,
        min_refresh_interval_seconds=60,
        max_stale_seconds=24 * 3600,
        clock=clock,
    )
    settings = TokenValidatorSettings(
        tenant_id=idp.tenant_id,
        audiences=(idp.audience,),
        required_scopes=frozenset({TEST_SCOPE}),
    )
    return TokenValidator(settings, provider)


def test_valid_token_yields_principal(idp: TestIdentityProvider, validator: TokenValidator) -> None:
    token = idp.issue_token(
        object_id="user-1", extra_claims={"name": "Ana", "email": "ana@example.com"}
    )

    principal = validator.validate(token)

    assert principal.object_id == "user-1"
    assert principal.tenant_id == idp.tenant_id
    assert principal.user_key == f"{idp.tenant_id}:user-1"
    assert principal.name == "Ana"
    assert TEST_SCOPE in principal.scopes


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"expires_in": -120}, "expired"),
        ({"not_before": int(time.time()) + 600}, "not valid yet"),
        ({"issuer": "https://evil.example/v2.0"}, "issuer"),
        ({"audience": "api://someone-else"}, "audience"),
        ({"tenant_id": "99999999-0000-0000-0000-000000000000"}, "different tenant"),
        ({"omit_claims": ["oid"]}, "object identifier"),
        ({"omit_claims": ["exp"]}, "'exp'"),
        ({"extra_claims": {"idtyp": "app"}}, "delegated"),
    ],
)
def test_invalid_claims_are_rejected(
    idp: TestIdentityProvider, validator: TokenValidator, overrides: dict, message: str
) -> None:
    with pytest.raises(InvalidToken, match=message):
        validator.validate(idp.issue_token(**overrides))


def test_missing_scope_is_rejected_with_insufficient_scope(
    idp: TestIdentityProvider, validator: TokenValidator
) -> None:
    with pytest.raises(InsufficientScope):
        validator.validate(idp.issue_token(scopes=["Other.Scope"]))


def test_invalid_signature_is_rejected(
    idp: TestIdentityProvider, validator: TokenValidator
) -> None:
    forged = idp.issue_token(signing_key=generate_untrusted_key())

    with pytest.raises(InvalidToken, match="signature"):
        validator.validate(forged)


def test_tampered_payload_is_rejected(idp: TestIdentityProvider, validator: TokenValidator) -> None:
    header, _payload, signature = idp.issue_token(object_id="user-1").split(".")
    other_payload = idp.issue_token(object_id="user-2").split(".")[1]

    with pytest.raises(InvalidToken):
        validator.validate(f"{header}.{other_payload}.{signature}")


@pytest.mark.parametrize("token", ["", "not-a-jwt", "a.b.c", "eyJhbGciOiJub25lIn0.e30."])
def test_malformed_tokens_are_rejected(validator: TokenValidator, token: str) -> None:
    with pytest.raises(InvalidToken):
        validator.validate(token)


def test_symmetric_algorithm_is_rejected(
    idp: TestIdentityProvider, validator: TokenValidator
) -> None:
    import jwt

    token = jwt.encode({"sub": "x"}, "s" * 32, algorithm="HS256", headers={"kid": idp.active_kid})

    with pytest.raises(InvalidToken, match="unsupported signing algorithm"):
        validator.validate(token)


def test_signing_key_rotation_is_handled(
    idp: TestIdentityProvider, validator: TokenValidator
) -> None:
    validator.validate(idp.issue_token())  # caches the first key set
    idp.rotate_key(retire_old=True)

    principal = validator.validate(idp.issue_token())  # unknown kid -> one refresh

    assert principal.object_id
    assert sum(url == idp.jwks_uri for url in idp.requests) == 2


def test_unknown_kid_refresh_is_rate_limited(
    idp: TestIdentityProvider, validator: TokenValidator, clock: FakeClock
) -> None:
    validator.validate(idp.issue_token())
    forged = idp.issue_token(kid="does-not-exist", signing_key=generate_untrusted_key())
    clock.now += 61

    for _ in range(5):
        with pytest.raises(InvalidToken, match="unknown key"):
            validator.validate(forged)

    assert sum(url == idp.jwks_uri for url in idp.requests) == 2  # initial + one refresh


def test_cached_keys_survive_identity_provider_outage(
    idp: TestIdentityProvider, validator: TokenValidator, clock: FakeClock
) -> None:
    validator.validate(idp.issue_token())
    idp.available = False
    clock.now += 3601  # cache expired, refresh fails, stale keys still within max_stale

    assert validator.validate(idp.issue_token()).object_id


def test_outage_without_cached_keys_is_reported_as_unavailable(
    idp: TestIdentityProvider, validator: TokenValidator
) -> None:
    idp.available = False

    with pytest.raises(IdentityProviderUnavailable):
        validator.validate(idp.issue_token())


def test_stale_keys_expire_after_max_stale(
    idp: TestIdentityProvider, validator: TokenValidator, clock: FakeClock
) -> None:
    validator.validate(idp.issue_token())
    idp.available = False
    clock.now += 24 * 3600 + 1

    with pytest.raises(IdentityProviderUnavailable):
        validator.validate(idp.issue_token())
