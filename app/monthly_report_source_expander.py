"""Bound source manager disclosure defaults to the current editor and sources."""
from hashlib import sha256
import json


def disclosure_key(prefix, scope):
    """A new report scope gets a new browser disclosure, not an old toggle."""
    if scope is None:
        raise ValueError("A source-manager disclosure requires its report scope")
    digest = sha256(json.dumps(scope, ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()[:24]
    return prefix + "_manager_disclosure_" + digest


def seeded_disclosure(state, key, identity, expanded, label=None):
    """Seed a disclosure's label/expanded default once per panel identity.

    Saving (including the tool's autosave on navigation) must not change UI
    state: a label or expanded default recomputed from saved data renames or
    closes the panel the person is looking at. The first render for an
    identity seeds both; later renders keep them and only the contents
    change. A different identity (another report/source/panel) reseeds.
    """
    stored = state.get(key)
    if not isinstance(stored, dict) or stored.get("identity") != identity:
        stored = {"identity": identity, "expanded": bool(expanded), "label": label}
        state[key] = stored
    return stored["expanded"], stored["label"]


def prune_defaults(state, key, scope, available):
    """Retire defaults for removed sources and across editor/scope changes."""
    if scope is None:
        raise ValueError("A source-manager disclosure requires its report scope")
    stored = state.get(key)
    if not isinstance(stored, dict) or stored.get("scope") != scope:
        stored = {"scope": scope, "defaults": {}}
    defaults = stored.get("defaults")
    if not isinstance(defaults, dict):
        defaults = {}
    valid = set(available)
    state[key] = {"scope": scope, "defaults": {k: v for k, v in defaults.items() if k in valid}}


def initial_expansion(state, key, scope, source_id, requested):
    """Seed once in this scope; subsequent native user toggles stay local."""
    stored = state.get(key)
    if scope is None or not isinstance(stored, dict) or stored.get("scope") != scope:
        raise ValueError("The source-manager disclosure scope was not initialized")
    defaults = stored["defaults"]
    if source_id not in defaults:
        # Copy on write: do not mutate a snapshot another callback has captured.
        state[key] = {"scope": scope, "defaults": {**defaults, source_id: bool(requested)}}
    return state[key]["defaults"][source_id]
