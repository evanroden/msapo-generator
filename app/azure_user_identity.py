"""Derive a stable convenience-memory scope from trusted Azure Easy Auth.

The caller must enable this only behind Container Apps' required-authentication
HTTP ingress. These headers are not credentials on an ordinary web server.
The result is a namespace for existing storage, not an authorization policy.
"""
from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Mapping
from uuid import UUID

_TENANT = {"tid", "http://schemas.microsoft.com/identity/claims/tenantid"}
_OBJECT = {"oid", "http://schemas.microsoft.com/identity/claims/objectidentifier"}
_MAX_HEADER = 32768


def _uuid(value):
    try:
        return str(UUID(value)) if isinstance(value, str) else ""
    except (ValueError, AttributeError):
        return ""


def azure_user_scope(headers: Mapping[str, str] | None, expected_tenant: str) -> str:
    """Return a 32-hex stable scope, or empty on any uncertainty.

    Never consume an email, display name, IP address, cookie, client-supplied
    query argument, or a cross-tenant identity as a fallback. Repeated and
    contradictory identity claims are rejected rather than resolved by order.
    """
    tenant = _uuid(expected_tenant)
    if not tenant or not isinstance(headers, Mapping):
        return ""
    # StreamlitHeaders.items() hides repeated header values. Check its native
    # get_all API when available so an ambiguous request is never accepted.
    get_all = getattr(headers, "get_all", None)
    if callable(get_all):
        try:
            matches = list(get_all("x-ms-client-principal"))
        except (TypeError, ValueError, KeyError):
            return ""
    else:
        matches = [v for k, v in headers.items()
                   if isinstance(k, str) and k.casefold() == "x-ms-client-principal"]
    if len(matches) != 1 or not isinstance(matches[0], str) or len(matches[0]) > _MAX_HEADER:
        return ""
    try:
        principal = json.loads(base64.b64decode(matches[0], validate=True))
    except (ValueError, TypeError, UnicodeDecodeError):
        return ""
    if not isinstance(principal, dict) or str(principal.get("auth_typ", "")).casefold() != "aad":
        return ""
    claims = principal.get("claims")
    if not isinstance(claims, list) or len(claims) > 512:
        return ""
    values = {"tenant": set(), "object": set()}
    for claim in claims:
        if not isinstance(claim, dict):
            return ""
        typ, value = claim.get("typ"), claim.get("val")
        if not isinstance(typ, str):
            return ""
        if typ in _TENANT or typ in _OBJECT:
            parsed = _uuid(value)
            if not parsed:
                return ""
            values["tenant" if typ in _TENANT else "object"].add(parsed)
    if values["tenant"] != {tenant} or len(values["object"]) != 1:
        return ""
    oid = next(iter(values["object"]))
    return hashlib.sha256(f"msapo-azure-user-v1:{tenant}:{oid}".encode("ascii")).hexdigest()[:32]
