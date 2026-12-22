"""The source-manager default is bounded by scope and available sources."""
import pytest

from app.monthly_report_source_expander import disclosure_key, initial_expansion, prune_defaults


def test_stable_defaults_prune_removed_sources_and_reset_for_each_report_scope():
    state = {}
    key = "editor_source_defaults"
    first = ("epoch-1", "contract", "site-1", ("site-1",), "2026-09")
    prune_defaults(state, key, first, ("a", "b"))
    assert initial_expansion(state, key, first, "a", True) is True
    assert initial_expansion(state, key, first, "a", False) is True
    assert initial_expansion(state, key, first, "b", False) is False
    prune_defaults(state, key, first, ("a",))
    assert state[key]["defaults"] == {"a": True}
    prune_defaults(state, key, first, ("a", "b"))
    assert initial_expansion(state, key, first, "b", True) is True
    for scope in (
        ("epoch-2", *first[1:]),
        (*first[:-1], "2026-10"),
        (first[0], first[1], "site-2", ("site-2",), first[-1]),
        (first[0], "other-contract", *first[2:]),
    ):
        prune_defaults(state, key, scope, ("a",))
        assert state[key]["defaults"] == {}
        assert initial_expansion(state, key, scope, "a", False) is False
        assert initial_expansion(state, key, scope, "a", True) is False
        assert len(state) == 1


def test_unscoped_or_stale_manager_default_is_rejected():
    state = {}
    with pytest.raises(ValueError):
        prune_defaults(state, "key", None, ("a",))
    with pytest.raises(ValueError):
        initial_expansion(state, "key", ("old",), "a", True)
    assert state == {}


def test_native_disclosure_key_is_stable_only_in_the_same_scope():
    scope = ("epoch-1", "contract", "site-1", ("site-1",), "2026-09")
    assert disclosure_key("source-a", scope) == disclosure_key("source-a", scope)
    assert disclosure_key("source-a", scope) != disclosure_key("source-a", ("epoch-2", *scope[1:]))
    assert disclosure_key("source-a", scope) != disclosure_key("source-b", scope)
    with pytest.raises(ValueError):
        disclosure_key("source-a", None)
