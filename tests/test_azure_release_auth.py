"""Auth gate must accept real CLI output and reject insecure configurations."""
import copy

import pytest

from scripts.azure_release_auth import protected_auth_response


@pytest.fixture
def auth():
    return {
        "platform": {"enabled": True},
        "globalValidation": {
            "unauthenticatedClientAction": "RedirectToLoginPage",
            "redirectToProvider": "azureactivedirectory",
        },
        "identityProviders": {"azureActiveDirectory": {
            "registration": {
                "clientId": "12345678-1234-1234-1234-123456789abc",
                "openIdIssuer": "https://login.example.test/tenant/v2.0",
            }
        }},
    }


def test_cli_and_arm_shapes_accept_registered_provider(auth):
    assert protected_auth_response(auth)
    assert protected_auth_response({"properties": auth})
    auth["identityProviders"]["azureActiveDirectory"]["enabled"] = True
    assert protected_auth_response(auth)


@pytest.mark.parametrize("change", [
    "platform_off", "provider_off", "provider_null", "missing_registration",
    "bad_client", "bad_issuer", "anonymous", "wrong_redirect", "missing_action",
])
def test_unsafe_or_ambiguous_config_is_rejected(auth, change):
    auth = copy.deepcopy(auth)
    aad = auth["identityProviders"]["azureActiveDirectory"]
    validation = auth["globalValidation"]
    if change == "platform_off":
        auth["platform"]["enabled"] = False
    elif change == "provider_off":
        aad["enabled"] = False
    elif change == "provider_null":
        aad["enabled"] = None
    elif change == "missing_registration":
        del aad["registration"]
    elif change == "bad_client":
        aad["registration"]["clientId"] = "not-a-uuid"
    elif change == "bad_issuer":
        aad["registration"]["openIdIssuer"] = "http://example.test"
    elif change == "anonymous":
        validation["unauthenticatedClientAction"] = "AllowAnonymous"
    elif change == "wrong_redirect":
        validation["redirectToProvider"] = "another-provider"
    else:
        del validation["unauthenticatedClientAction"]
    assert not protected_auth_response(auth)


@pytest.mark.parametrize("payload", [None, [], {}, {"properties": None}])
def test_malformed_response_fails_closed(payload):
    assert not protected_auth_response(payload)
