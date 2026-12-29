# Copyright (c) 2026 Imperal, Inc., Valentin Scerbacov, and contributors
# Licensed under the AGPL-3.0 License. See LICENSE file for details.
from __future__ import annotations

import asyncio
import logging
import threading
import time

import jwt
from jwt import PyJWKClient

from imperal_sdk._shared_http import shared_http
from imperal_sdk.types.identity import UserContext

logger = logging.getLogger(__name__)


class AuthError(Exception):
    pass


_REQUIRED_JWT_CLAIMS = ["sub", "exp", "iat"]


class ImperalAuth:
    def __init__(
        self,
        gateway_url: str = "https://auth.imperal.io",
        *,
        audience: str | list[str] | None = None,
        issuer: str | None = None,
        jwks_cache_seconds: int = 3600,
        leeway: int = 0,
    ):
        self._gateway_url = gateway_url.rstrip("/")
        self._audience = audience
        self._issuer = issuer
        self._leeway = leeway
        self._jwks_client: PyJWKClient | None = None
        self._jwks_last_refresh: float = 0.0
        self._jwks_cache_seconds: int = jwks_cache_seconds
        self._jwks_lock = threading.Lock()

    def _get_jwks_client(self, *, force_refresh: bool = False) -> PyJWKClient:
        with self._jwks_lock:
            now = time.monotonic()
            if (
                force_refresh
                or self._jwks_client is None
                or (now - self._jwks_last_refresh) > self._jwks_cache_seconds
            ):
                jwks_url = f"{self._gateway_url}/v1/auth/.well-known/jwks.json"
                self._jwks_client = PyJWKClient(jwks_url)
                self._jwks_last_refresh = now
            return self._jwks_client

    def _decode_with_client(self, token: str, jwks_client: PyJWKClient) -> UserContext:
        signing_key = jwks_client.get_signing_key_from_jwt(token)
        decode_options: dict[str, object] = {
            "require": list(_REQUIRED_JWT_CLAIMS),
            "verify_aud": self._audience is not None,
            "verify_iss": self._issuer is not None,
        }
        decode_kwargs: dict[str, object] = {
            "algorithms": ["RS256"],
            "options": decode_options,
            "leeway": self._leeway,
        }
        if self._audience is not None:
            decode_kwargs["audience"] = self._audience
        if self._issuer is not None:
            decode_kwargs["issuer"] = self._issuer

        payload = jwt.decode(token, signing_key.key, **decode_kwargs)
        return UserContext(
            imperal_id=payload["sub"],
            email=payload.get("email", ""),
            tenant_id=payload.get("tenant_id", "default"),
            org_id=payload.get("org_id"),
            role=payload.get("role", "user"),
            scopes=payload.get("scopes", []),
        )

    def verify(self, token: str) -> UserContext:
        """Verify RS256 JWT against gateway JWKS with strict claim validation.

        Both the primary path and the JWKS-rotation fallback enforce identical
        ``require=["sub", "exp", "iat"]``, ``algorithms=["RS256"]``, and
        configured ``audience`` / ``issuer`` checks.
        """
        if not token or not isinstance(token, str):
            raise AuthError("Missing or malformed token")
        try:
            jwks_client = self._get_jwks_client()
            return self._decode_with_client(token, jwks_client)
        except jwt.ExpiredSignatureError:
            raise AuthError("Token expired")
        except (
            jwt.MissingRequiredClaimError,
            jwt.InvalidAudienceError,
            jwt.InvalidIssuerError,
            jwt.ImmatureSignatureError,
        ) as e:
            raise AuthError(f"Invalid token: {e}")
        except jwt.InvalidSignatureError as e:
            # Key may have rotated - refresh JWKS once and re-verify with the exact same strict policy.
            try:
                jwks_client = self._get_jwks_client(force_refresh=True)
                return self._decode_with_client(token, jwks_client)
            except jwt.ExpiredSignatureError:
                raise AuthError("Token expired")
            except jwt.InvalidTokenError as retry_err:
                raise AuthError(f"Invalid token: {retry_err}")
            except Exception:
                raise AuthError(f"Token verification failed: {e}")
        except jwt.InvalidTokenError as e:
            raise AuthError(f"Invalid token: {e}")
        except Exception as e:
            # JWKS lookup/network/unknown-kid failure: force-refresh once with full strict decode.
            try:
                jwks_client = self._get_jwks_client(force_refresh=True)
                return self._decode_with_client(token, jwks_client)
            except jwt.ExpiredSignatureError:
                raise AuthError("Token expired")
            except jwt.InvalidTokenError as retry_err:
                raise AuthError(f"Invalid token: {retry_err}")
            except Exception:
                raise AuthError(f"Token verification failed: {e}")

    async def verify_async(self, token: str) -> UserContext:
        """Non-blocking wrapper over :meth:`verify` safe for async ASGI loops."""
        return await asyncio.to_thread(self.verify, token)

    async def get_user_info(self, token: str) -> dict:
        async with shared_http() as client:
            resp = await client.get(
                f"{self._gateway_url}/v1/auth/me",
                headers={"Authorization": f"Bearer {token}"},
            )
            resp.raise_for_status()
            return resp.json()
