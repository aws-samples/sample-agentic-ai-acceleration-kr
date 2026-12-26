"""
Bearer-token verification and role checks, for Cognito and OIDC providers.

The frontend's role gate is a convenience, not a control: it hides admin
buttons but cannot stop a direct call to /api/*. These dependencies are what
actually enforce the boundary.

Two kinds of token arrive, told apart by `iss`:

- **Cognito access token** from the password login (/api/auth/login). Cognito
  puts cognito:groups on both tokens, but the access token is the API
  authorisation token, carries no `aud`, and the admin group is `admin`.
- **OIDC id_token** from a browser PKCE login against a configured provider
  (Microsoft Entra ID). The id_token is the one that carries groups and the
  client-id audience; the provider's own groups-claim / admin rules decide the
  role (core/config.OIDCProvider).

Either path yields the same AuthUser, so nothing downstream knows which IdP
signed someone in — except `provider`, kept so per-user records can say so.
"""
import logging
import time
from typing import Any, Callable, Dict, List, Optional

import jwt
from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel, Field

import core.oidc_verifier as ov
from core import config
from core.identity import cognito_issuer, principal_id

logger = logging.getLogger(__name__)

ADMIN_GROUP = "admin"
# A Cognito group named `team:<name>` makes its members part of team <name>.
# Teams decide which registry records a person sees, which harness execution
# role their harnesses run under, and which models they may pick.
TEAM_GROUP_PREFIX = "team:"
COGNITO_PROVIDER_ID = "cognito"

# Entra puts group *object ids* in the token, not `team:` names. The team
# service maps those ids to team names (TeamConfig.entra_group_ids); wired in
# core/dependencies.py so this module stays free of storage. None = no mapping.
entra_team_resolver: Optional[Callable[[List[str]], List[str]]] = None


def with_entra_teams(groups: List[str]) -> List[str]:
    """`groups` plus a `team:<name>` entry for every team the ids map to. A
    failing resolver changes nothing: a directory blip must not log people out."""
    if entra_team_resolver is None:
        return list(groups)
    try:
        teams = entra_team_resolver([g for g in groups if isinstance(g, str)])
    except Exception:
        logger.warning("Entra team mapping failed; using token groups only", exc_info=True)
        return list(groups)
    out = list(groups)
    for name in teams:
        tag = f"{TEAM_GROUP_PREFIX}{name}"
        if tag not in out:
            out.append(tag)
    return out


class TokenInvalid(Exception):
    """The bearer token failed verification."""


class AuthUser(BaseModel):
    # Platform principal ID derived from the verified issuer and its subject.
    sub: str = ""
    issuer: str = Field(default="", exclude=True)
    idp_sub: str = Field(default="", exclude=True)
    username: str
    email: str = ""
    name: str = ""
    groups: List[str] = []
    # "admin" | "user". Empty means "derive from groups" (the Cognito rule),
    # which keeps callers that build an AuthUser from groups alone working.
    role: str = ""
    # Which login produced this user: "cognito" or an OIDC provider id.
    provider: str = ""
    # The original credential remains the revocation reference throughout a turn.
    token_issued_at: Optional[int] = Field(default=None, exclude=True)
    token_expires_at: Optional[int] = Field(default=None, exclude=True)

    @property
    def uses_cognito_directory(self) -> bool:
        if self.issuer:
            return self.issuer == _cognito_issuer()
        return self.provider in ("", COGNITO_PROVIDER_ID)

    @property
    def is_admin(self) -> bool:
        if self.role:
            return self.role == "admin"
        return ADMIN_GROUP in self.groups

    @property
    def teams(self) -> List[str]:
        """Team names from `team:` groups, in group order, without duplicates."""
        seen: List[str] = []
        for group in self.groups:
            if isinstance(group, str) and group.startswith(TEAM_GROUP_PREFIX):
                name = group[len(TEAM_GROUP_PREFIX):]
                if name and name not in seen:
                    seen.append(name)
        return seen


# PyJWKClient caches the fetched JWKS, so this is built once per pool.
_jwk_client: Optional[jwt.PyJWKClient] = None


def reset_verifier_cache() -> None:
    """Drop the cached JWKS clients. Used by tests."""
    global _jwk_client
    _jwk_client = None
    ov.reset_verifier_cache()


def _cognito_issuer() -> str:
    return cognito_issuer(config.COGNITO_REGION, config.COGNITO_USER_POOL_ID)


def _jwks() -> jwt.PyJWKClient:
    global _jwk_client
    if _jwk_client is None:
        _jwk_client = jwt.PyJWKClient(f"{_cognito_issuer()}/.well-known/jwks.json")
    return _jwk_client


def _decode_token(token: str) -> dict:
    """Verify a Cognito token's signature, expiry and issuer. Raises TokenInvalid."""
    try:
        signing_key = _jwks().get_signing_key_from_jwt(token)
        return jwt.decode(
            token,
            signing_key.key,
            algorithms=["RS256"],
            issuer=_cognito_issuer(),
            # Cognito access tokens carry no `aud`, so audience is not checked.
            options={"verify_aud": False, "require": ["exp"]},
        )
    except jwt.PyJWKClientConnectionError as exc:
        raise ov.OIDCConfigError("Cognito signing keys unavailable") from exc
    except Exception as exc:
        raise TokenInvalid(str(exc)) from exc


def _bearer_token(request: Request) -> str:
    header = request.headers.get("Authorization") or ""
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise HTTPException(status_code=401, detail="인증이 필요합니다.")
    return token.strip()


def cognito_login_enabled() -> bool:
    """The password form needs the app client; verification needs the pool."""
    return bool(config.COGNITO_USER_POOL_ID and config.COGNITO_USER_POOL_CLIENT_ID)


def _revocations():
    """The shared revocation store, or None without a users table. Lazy: the
    dependency module imports this one."""
    from core.dependencies import token_revocations

    return token_revocations


def _require_subject(claims: Dict[str, Any]) -> None:
    """A verified token that names no `sub` is still nobody.

    Threads, memory scopes, the usage ledger and the daily cost limit are keyed
    by `sub`. An empty one would own every unowned row, and would spend with no
    ledger row and so no limit. Both IdPs always send it; this is the line that
    says we rely on that.
    """
    if not isinstance(claims.get("sub"), str) or not claims["sub"]:
        logger.info("Rejected bearer token without a subject")
        raise HTTPException(status_code=401, detail="유효하지 않은 토큰입니다.")


def _refuse_if_revoked(sub: str, claims: Dict[str, Any], *, privileged: bool) -> None:
    """Refuse a token issued before its holder lost standing.

    Disabled, deleted, demoted or removed from a team since the token was
    issued: its claims are stale by decision, not by expiry. Both sign-in paths
    call this — an IdP token is verified offline too, so without it a blocked
    Entra user kept every right the token named until it expired.

    `privileged` (the token names admin rights) decides what an unreadable
    block list means: refuse the admin, admit everyone else (TokenRevocations).
    """
    revocations = _revocations()
    if revocations is None:
        return
    from services.token_revocation import RevocationUnavailable

    try:
        # Older server versions wrote cut-offs under the raw subject. A legacy
        # denial remains effective for every possible holder until it expires.
        stale = revocations.revoked(sub, claims.get("iat"), fail_closed=privileged) or revocations.revoked(
            claims["sub"], claims.get("iat"), fail_closed=privileged
        )
    except RevocationUnavailable:
        # Whether this admin was demoted cannot be read: do not act on it.
        raise HTTPException(status_code=503, detail="잠시 후 다시 시도해 주세요.")
    if stale:
        raise HTTPException(status_code=401, detail="다시 로그인해 주세요.")


def still_signed_in(user: AuthUser) -> bool:
    """Whether the credential this user arrived with would still be accepted.

    For work the server starts on someone's behalf after their request ended.
    An unreadable block list is a no: nobody is waiting on the answer, so there
    is nothing to weigh against running for a person who was just blocked.
    """
    if user.token_expires_at is not None and user.token_expires_at <= time.time():
        return False
    revocations = _revocations()
    if revocations is None:
        return True
    try:
        return not any(
            revocations.revoked(sub, user.token_issued_at, fail_closed=True)
            for sub in {user.sub, user.idp_sub} if sub
        )
    except Exception:
        logger.warning("Could not read the block list for a queued request", exc_info=True)
        return False


def _user_from_cognito(token: str) -> AuthUser:
    client_id = config.COGNITO_USER_POOL_CLIENT_ID
    if not client_id:
        raise HTTPException(status_code=503, detail="Cognito 앱 클라이언트가 설정되지 않았습니다.")
    try:
        claims = _decode_token(token)
    except ov.OIDCConfigError as exc:
        logger.warning("Cognito verification unavailable: %s", exc)
        raise HTTPException(status_code=503, detail="인증 서비스를 일시적으로 사용할 수 없습니다.") from exc
    except TokenInvalid as exc:
        logger.info("Rejected Cognito bearer token: %s", exc)
        raise HTTPException(status_code=401, detail="유효하지 않은 토큰입니다.")

    if claims.get("token_use") != "access":
        raise HTTPException(
            status_code=401,
            detail="액세스 토큰이 필요합니다 (id 토큰은 사용할 수 없습니다).",
        )

    # A token from another app client of the same pool is not one this
    # application issued, whatever groups it names.
    if claims.get("client_id") != client_id:
        logger.info("Rejected Cognito token issued to another app client")
        raise HTTPException(status_code=401, detail="유효하지 않은 토큰입니다.")

    _require_subject(claims)

    issuer = _cognito_issuer()
    sub = principal_id(issuer, claims["sub"])
    claimed = claims.get("cognito:groups")
    _refuse_if_revoked(sub, claims, privileged=isinstance(claimed, list) and ADMIN_GROUP in claimed)

    groups = claims.get("cognito:groups")
    groups = list(groups) if isinstance(groups, list) else []
    return AuthUser(
        sub=sub,
        issuer=issuer,
        idp_sub=claims["sub"],
        token_issued_at=claims.get("iat"),
        token_expires_at=int(claims["exp"]),
        username=claims.get("username") or claims.get("sub") or "",
        groups=groups,
        role="admin" if ADMIN_GROUP in groups else "user",
        provider=COGNITO_PROVIDER_ID,
    )


def _user_from_oidc(token: str) -> AuthUser:
    try:
        claims, provider = ov.verify_any(token, config.OIDC_PROVIDERS)
    except ov.OIDCVerifyError as exc:
        logger.info("Rejected OIDC bearer token: %s", exc)
        raise HTTPException(status_code=401, detail="유효하지 않은 토큰입니다.")
    except ov.OIDCConfigError as exc:
        logger.error("OIDC verification unavailable: %s", exc)
        raise HTTPException(status_code=503, detail="인증 서비스를 일시적으로 사용할 수 없습니다.")

    _require_subject(claims)

    groups = provider.groups_of(claims)
    groups = with_entra_teams(groups)
    if not provider.allows(groups):
        raise HTTPException(status_code=403, detail="이 애플리케이션에 대한 접근 권한이 없습니다.")

    email = claims.get(config.OIDC_EMAIL_CLAIM) or claims.get("preferred_username") or ""
    if "@" not in str(email):
        email = ""
    # Only the standard email claim is covered by email_verified. Display names
    # and preferred_username may change independently of mailbox ownership.
    verified_email = claims.get("email") if claims.get("email_verified") is True else None
    role = provider.role_for(verified_email if isinstance(verified_email, str) else "", groups)
    issuer = provider.issuer
    sub = principal_id(issuer, claims["sub"])
    _refuse_if_revoked(sub, claims, privileged=role == "admin")
    name = claims.get(config.OIDC_NAME_CLAIM) or ""
    return AuthUser(
        sub=sub,
        issuer=issuer,
        idp_sub=claims["sub"],
        token_issued_at=claims.get("iat"),
        token_expires_at=int(claims["exp"]),
        username=claims.get("preferred_username") or email or claims.get("sub") or "",
        email=str(email),
        name=str(name),
        groups=groups,
        role=role,
        provider=provider.id,
    )


def current_user(request: Request) -> AuthUser:
    """Any authenticated caller. Read paths use this without checking the role."""
    if not config.AUTH_ENFORCED:
        # Local development without any identity provider.
        return AuthUser(sub="local", username="local", groups=[ADMIN_GROUP], role="admin", provider="local")

    if not config.COGNITO_USER_POOL_ID and not config.OIDC_PROVIDERS:
        # Fail closed: an unconfigured IdP must not silently disable auth.
        raise HTTPException(
            status_code=503,
            detail=(
                "COGNITO_USER_POOL_ID 도 OIDC provider 도 설정되지 않아 요청을 "
                "인증할 수 없습니다."
            ),
        )

    token = _bearer_token(request)
    try:
        issuer = ov.unverified_issuer(token)
    except ov.OIDCVerifyError:
        raise HTTPException(status_code=401, detail="유효하지 않은 토큰입니다.")

    # Routing only: the chosen path re-verifies `iss` against the signature.
    if config.COGNITO_USER_POOL_ID and issuer == _cognito_issuer():
        return _user_from_cognito(token)
    if config.OIDC_PROVIDERS:
        return _user_from_oidc(token)
    # Cognito-only deployment handed a token from somewhere else.
    logger.info("Rejected bearer token from unknown issuer %s", issuer or "(none)")
    raise HTTPException(status_code=401, detail="유효하지 않은 토큰입니다.")


def require_admin(user: AuthUser = Depends(current_user)) -> AuthUser:
    """Write paths. 403 rather than 401: the caller is known, just unprivileged."""
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="관리자 권한이 필요합니다.")
    return user
