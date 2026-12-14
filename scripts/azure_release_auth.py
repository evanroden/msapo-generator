"""Validate the Azure CLI auth response without printing private configuration."""
from __future__ import annotations

import json
import sys
from urllib.parse import urlsplit
from uuid import UUID


def protected_auth_response(payload: object) -> bool:
    if not isinstance(payload, dict):
        return False
    # Azure CLI returns auth fields at the top level; ARM-style fixtures may
    # wrap them in properties. Do not fall back from an invalid wrapper.
    config = payload.get("properties", payload)
    if not isinstance(config, dict):
        return False
    platform = config.get("platform")
    validation = config.get("globalValidation")
    providers = config.get("identityProviders")
    if not all(isinstance(item, dict) for item in (platform, validation, providers)):
        return False
    if platform.get("enabled") is not True:
        return False
    aad = providers.get("azureActiveDirectory")
    if not isinstance(aad, dict) or aad.get("enabled", True) is not True:
        return False
    registration = aad.get("registration")
    if not isinstance(registration, dict):
        return False
    try:
        UUID(registration.get("clientId", ""))
        issuer = urlsplit(registration.get("openIdIssuer", ""))
    except (TypeError, ValueError, AttributeError):
        return False
    if issuer.scheme != "https" or not issuer.hostname:
        return False
    action = validation.get("unauthenticatedClientAction")
    if action not in {"Return401", "Return403", "RedirectToLoginPage"}:
        return False
    if action == "RedirectToLoginPage" and str(
        validation.get("redirectToProvider", "")
    ).casefold() != "azureactivedirectory":
        return False
    return True


def main() -> int:
    try:
        data = json.load(sys.stdin)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return 1
    return 0 if protected_auth_response(data) else 1


if __name__ == "__main__":
    raise SystemExit(main())
