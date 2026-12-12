"""Authentication for the hosted API (ADR 0010).

`v1.0` had none, deliberately: `roc serve` bound `127.0.0.1` and the only caller was the
person at the keyboard. Hosting it changes who can reach `POST /api/approvals/{id}` and
`PUT /api/admin/halt`, and an open approval endpoint would make the project's central claim —
that a human approves every write (I2) — false in the one deployment anybody can see.

Two levels, because reading an incident and approving a write are different acts:

* **viewer** — any signed-in Supabase user. Can list runs, read reports, watch the event
  stream, start a run.
* **approver** — a signed-in user whose email is in `ROC_APPROVERS`. Can decide an approval,
  resume a thread, and set or clear HALT.

The approver's email is what lands in the `approvals` table and the audit chain, so the
governance record names a real account rather than `human:whoever-had-the-url`.

**Fail closed.** `auth_mode()` returns "supabase" whenever auth is configured, and
`require_auth_for_bind()` refuses to serve on a non-loopback address without it — so
forgetting to set `ROC_AUTH` cannot quietly expose an open console. Loopback keeps working
with no configuration at all, which is what every test and every local `roc serve` does.
"""

from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Literal

from fastapi import Depends, HTTPException, Request, status

from roc.logging import get_logger
from roc.settings import RocSettings, get_settings

logger = get_logger(__name__)

AuthMode = Literal["off", "supabase"]

#: Supabase signs user tokens with this audience claim.
SUPABASE_AUDIENCE = "authenticated"
#: ES256/RS256 for projects on asymmetric JWT keys (the default for new projects), HS256 for
#: the legacy shared secret. Which one a token used is read from its own header.
ASYMMETRIC_ALGORITHMS = ("ES256", "RS256", "EdDSA")
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})


class AuthNotConfigured(RuntimeError):
    """Raised at startup, not per request: serving in the open with no way to check callers."""


@dataclass(frozen=True)
class Principal:
    """Who is making a request, as the audit log should name them."""

    subject: str
    email: str
    is_approver: bool

    @property
    def actor(self) -> str:
        """The `actor` string for the audit chain (§9.12.3's `human:<name>` form)."""
        return f"human:{self.email or self.subject}"


#: The principal every request carries when auth is off — a single local operator. Named so
#: an audit row from a local run is still honest about who acted.
LOCAL_OPERATOR = Principal(subject="local", email="local-operator", is_approver=True)


def auth_mode(settings: RocSettings | None = None) -> AuthMode:
    """ "supabase" when a Supabase project is configured (or `ROC_AUTH=supabase`), else "off"."""
    settings = settings or get_settings()
    if settings.auth == "supabase":
        return "supabase"
    if settings.auth == "off":
        return "off"
    return "supabase" if settings.supabase_url else "off"


def approver_emails(settings: RocSettings | None = None) -> frozenset[str]:
    settings = settings or get_settings()
    raw = settings.approvers or ""
    return frozenset(part.strip().lower() for part in raw.split(",") if part.strip())


def require_auth_for_bind(host: str, settings: RocSettings | None = None) -> None:
    """Refuse to serve on a public address with no authentication (fail closed).

    §9.14.2 made `roc serve` loopback-only; this is the rule that replaces it now that the
    API can be hosted. A missing `ROC_SUPABASE_URL` is a configuration mistake, and the
    failure mode of guessing is an internet-reachable approval endpoint.
    """
    settings = settings or get_settings()
    if host in LOOPBACK_HOSTS or auth_mode(settings) == "supabase":
        return
    raise AuthNotConfigured(
        f"refusing to serve on {host!r} without authentication: set ROC_SUPABASE_URL "
        "(and ROC_APPROVERS), or bind 127.0.0.1. An open /api/approvals endpoint would let "
        "anyone approve a write, which is the one thing this system exists to prevent."
    )


@lru_cache(maxsize=4)
def _jwk_client(jwks_url: str) -> Any:
    """Supabase's JWKS, fetched once and cached (PyJWT caches the keys internally too)."""
    import jwt

    return jwt.PyJWKClient(jwks_url, cache_keys=True)


def _decode(token: str, settings: RocSettings) -> dict[str, Any]:
    """Verify a Supabase access token and return its claims.

    Asymmetric keys (the default for new projects) verify against the project's JWKS; a
    project still on the legacy shared secret verifies with `ROC_SUPABASE_JWT_SECRET`. The
    token's own header decides which, so both work without configuration gymnastics.
    """
    import jwt

    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError as exc:
        raise _unauthorized(f"malformed token: {exc}") from exc

    algorithm = str(header.get("alg", ""))
    try:
        if algorithm in ASYMMETRIC_ALGORITHMS:
            base = str(settings.supabase_url or "").rstrip("/")
            signing_key = _jwk_client(
                f"{base}/auth/v1/.well-known/jwks.json"
            ).get_signing_key_from_jwt(token)
            claims = jwt.decode(
                token,
                signing_key.key,
                algorithms=list(ASYMMETRIC_ALGORITHMS),
                audience=SUPABASE_AUDIENCE,
            )
        elif algorithm == "HS256":
            secret = settings.supabase_jwt_secret
            if not secret:
                raise _unauthorized("token is HS256-signed but ROC_SUPABASE_JWT_SECRET is not set")
            claims = jwt.decode(
                token,
                secret,
                algorithms=["HS256"],
                audience=SUPABASE_AUDIENCE,
            )
        else:
            raise _unauthorized(f"unsupported token algorithm {algorithm!r}")
    except HTTPException:
        raise
    except jwt.PyJWTError as exc:
        raise _unauthorized(f"token rejected: {exc}") from exc
    return dict(claims)


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=detail)


def _bearer_token(request: Request) -> str:
    header = request.headers.get("authorization") or ""
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise _unauthorized("missing bearer token")
    return token.strip()


def principal_from_request(request: Request) -> Principal:
    """The caller's identity, or `LOCAL_OPERATOR` when auth is off.

    Overridable through `app.state.principal_resolver` so the API tests can exercise the
    authorised and unauthorised paths without a Supabase project or a network call.
    """
    resolver = getattr(request.app.state, "principal_resolver", None)
    if resolver is not None:
        return resolver(request)  # type: ignore[no-any-return]

    settings = get_settings()
    if auth_mode(settings) == "off":
        return LOCAL_OPERATOR

    claims = _decode(_bearer_token(request), settings)
    email = str(claims.get("email") or "").lower()
    subject = str(claims.get("sub") or "")
    if not subject:
        raise _unauthorized("token has no subject")
    return Principal(
        subject=subject, email=email, is_approver=bool(email) and email in approver_emails(settings)
    )


def require_viewer(request: Request) -> Principal:
    """Any signed-in user (everyone, when auth is off)."""
    return principal_from_request(request)


def require_approver(principal: Principal = Depends(require_viewer)) -> Principal:
    """A signed-in user on the `ROC_APPROVERS` allowlist.

    403, not 401: the caller proved who they are and the answer is still no. Logged with the
    email, because an attempt to approve by someone who may not is worth knowing about.
    """
    if not principal.is_approver:
        logger.warning("approval refused for %s: not in ROC_APPROVERS", principal.email or "?")
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"{principal.email or principal.subject} is not an approver. "
                "Add the address to ROC_APPROVERS to grant it."
            ),
        )
    return principal
