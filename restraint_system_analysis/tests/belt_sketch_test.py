"""The belt sketch of the chart tooltips: which belt pieces a chart line names."""

import pytest

dash = pytest.importorskip("dash")


@pytest.fixture(scope="module")
def page():
    dash.Dash(__name__, use_pages=True, pages_folder="")   # register_page needs an app
    from GUI.layout.pages import restraint_page
    return restraint_page


LAYOUT = {
    "lines": [[[0, 0, 0], [0, 1, 1]], [[0, 1, 1], [0, 2, 2]], [[0, 5, 0], [0, 6, 0]]],
    "line_elements": [11, 12, 13],
    "line_parts": [100, 100, 100],
    "quads": [[[0, 2, 2], [0, 3, 2], [0, 3, 3], [0, 2, 3]],
              [[0, 3, 0], [0, 4, 0], [0, 4, 1], [0, 3, 1]]],
    "quad_parts": [200, 300],
    "points": [{"label": "Retractor", "kind": "retractor", "xyz": [0, 0, 0]},
               {"label": "Buckle tongue", "kind": "slipring", "xyz": [0, 4, 0]},
               {"label": "Anchor (element 13)", "kind": "anchor", "xyz": [0, 6, 0]}],
    "part_labels": {"200": "Shoulder webbing", "300": "Lap webbing", "100": "1D belt"},
    "sections": [{"label": "Retractor → Shoulder webbing", "kind": "1D",
                  "elements": [11, 12], "part": None},
                 {"label": "Shoulder webbing", "kind": "2D", "elements": [], "part": 200}],
    "contacts": {"Belt → occupant": [200, 300]},
}


def test_sections_parts_contacts_and_points(page) -> None:
    match = page._sketch_matches
    assert match("Retractor → Shoulder webbing", LAYOUT) == ({0, 1}, set(), set())
    assert match("Shoulder webbing", LAYOUT) == (set(), {0}, set())
    assert match("Belt → occupant", LAYOUT) == (set(), {0, 1}, set())
    assert match("1D belt", LAYOUT) == ({0, 1, 2}, set(), set())
    # a point by its name, also when the chart adds a note in brackets
    assert match("Retractor (retractor force)", LAYOUT)[2] == {0}
    assert match("Anchor (element 13)", LAYOUT)[2] == {2}
    # buckle side: the tongue and the webbing part of that side
    lines, quads, points = match("Buckle tongue: Lap webbing side", LAYOUT)
    assert quads == {1} and points == {1}
    # a slip through a ring: the section and the ring
    lines, quads, points = match("Shoulder webbing: through Buckle tongue", LAYOUT)
    assert quads == {0} and points == {1}
    assert match("something else", LAYOUT) == (set(), set(), set())
