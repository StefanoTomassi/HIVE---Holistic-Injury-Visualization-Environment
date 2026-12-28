"""Regression tests for the callback-context parsing helper.

Dash sends one entry per declared Input/State argument in
``ctx.inputs_list`` / ``ctx.states_list``; a wildcard (ALL) argument's entry
is a list of per-component dicts. ``component_entries`` flattens both cases.
Skipped when Dash is not installed in the test environment.
"""

import pytest

pytest.importorskip("dash")
pytest.importorskip("dash_bootstrap_components")

from GUI.layout.pages.criteria_panel import component_entries


def test_component_entries_flattens_wildcard_lists():
    entries = [
        [
            {"id": {"type": "dd", "group": "a"}, "property": "value", "value": 1},
            {"id": {"type": "dd", "group": "b"}, "property": "value", "value": 2},
        ],
        {"id": "store", "property": "data", "value": None},
    ]
    flat = list(component_entries(entries))
    assert [entry["id"] for entry in flat] == [
        {"type": "dd", "group": "a"},
        {"type": "dd", "group": "b"},
        "store",
    ]
    assert [entry["value"] for entry in flat] == [1, 2, None]


def test_component_entries_passes_plain_dicts_through():
    entries = [{"id": "a", "property": "value", "value": 1}]
    assert list(component_entries(entries)) == entries


def test_component_entries_handles_empty_wildcard():
    assert list(component_entries([[]])) == []
