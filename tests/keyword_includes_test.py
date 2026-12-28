"""Unit tests for *INCLUDE resolution and card merging in keyword_reader."""

from pathlib import Path

import pytest

from core.io.keyword_reader import (
    merge_keyword_cards,
    read_keywords,
    resolve_include_files,
)


def _write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def test_resolve_plain_include_relative_to_including_file(tmp_path):
    main = _write(tmp_path / "main.k", "*KEYWORD\n*INCLUDE\nsubs/parts.k\n*END\n")
    included = _write(tmp_path / "subs" / "parts.k", "*PART\nRib\n 1 1 1\n")
    assert resolve_include_files([main]) == [str(main), str(included)]


def test_resolve_nested_includes_depth_first(tmp_path):
    main = _write(tmp_path / "main.k", "*INCLUDE\na.k\n")
    a = _write(tmp_path / "a.k", "*INCLUDE\nb.k\n")
    b = _write(tmp_path / "b.k", "*PART\nRib\n 1 1 1\n")
    assert resolve_include_files([main]) == [str(main), str(a), str(b)]


def test_resolve_absolute_include_path(tmp_path):
    included = _write(tmp_path / "elsewhere" / "abs.k", "*PART\nRib\n 1 1 1\n")
    main = _write(tmp_path / "main.k", f"*INCLUDE\n{included}\n")
    assert resolve_include_files([main]) == [str(main), str(included)]


def test_resolve_breaks_include_cycles(tmp_path):
    a = _write(tmp_path / "a.k", "*INCLUDE\nb.k\n")
    b = _write(tmp_path / "b.k", "*INCLUDE\na.k\n")
    assert resolve_include_files([a]) == [str(a), str(b)]


def test_resolve_deduplicates_shared_includes(tmp_path):
    shared = _write(tmp_path / "shared.k", "*PART\nRib\n 1 1 1\n")
    first = _write(tmp_path / "first.k", "*INCLUDE\nshared.k\n")
    second = _write(tmp_path / "second.k", "*INCLUDE\nshared.k\n")
    assert resolve_include_files([first, second]) == [
        str(first),
        str(shared),
        str(second),
    ]


def test_resolve_warns_and_skips_missing_includes(tmp_path):
    main = _write(tmp_path / "deck" / "main.k", "*INCLUDE\nmissing.k\n")
    warnings = []
    assert resolve_include_files([main], warnings) == [str(main)]
    assert len(warnings) == 1
    assert "missing.k" in warnings[0]


def test_resolve_skips_falsy_entries_and_accepts_single_path(tmp_path):
    main = _write(tmp_path / "main.k", "*KEYWORD\n")
    assert resolve_include_files([None, "", main]) == [str(main)]
    assert resolve_include_files(main) == [str(main)]
    assert resolve_include_files(None) == []


def test_resolve_include_transform_and_include_path(tmp_path):
    quoted = _write(tmp_path / "quoted.k", "*PART\nRib\n 1 1 1\n")
    transformed = _write(tmp_path / "other.k", "*PART\nRail\n 2 1 1\n")
    via_path = _write(tmp_path / "some" / "dir" / "via_path.k", "*PART\nBeam\n 3 1 1\n")
    main = _write(
        tmp_path / "main.k",
        "*INCLUDE\n"
        '$ a comment line\n'
        '"quoted.k"\n'
        "*INCLUDE_PATH\n"
        "some/dir\n"
        "*INCLUDE_TRANSFORM\n"
        "other.k\n"
        "*INCLUDE\n"
        "via_path.k\n",
    )
    # The quoted *INCLUDE, the *INCLUDE_TRANSFORM file and the file found
    # through the *INCLUDE_PATH folder are all resolved automatically.
    assert resolve_include_files([main]) == [
        str(main),
        str(quoted),
        str(transformed),
        str(via_path),
    ]


def test_resolve_include_path_relative_to_root_keyword(tmp_path):
    shared = _write(tmp_path / "includes" / "shared.k", "*PART\nRib\n 1 1 1\n")
    main = _write(
        tmp_path / "deck" / "main.k",
        "*INCLUDE_PATH\n../includes\n*INCLUDE\nshared.k\n",
    )
    assert resolve_include_files([main]) == [str(main), str(shared)]


def test_resolve_include_transform_transform_cards_are_ignored(tmp_path):
    transformed = _write(tmp_path / "other.k", "*PART\nRail\n 2 1 1\n")
    main = _write(
        tmp_path / "main.k",
        "*INCLUDE_TRANSFORM\n"
        "other.k\n"
        " 1 2 3 4 5 6 7 8\n"  # transform card, not an include entry
        "*INCLUDE\n"
        "other.k\n",
    )
    assert resolve_include_files([main]) == [str(main), str(transformed)]


def test_resolve_warns_for_missing_include_variant(tmp_path):
    main = _write(tmp_path / "deck" / "main.k", "*INCLUDE_TRANSFORM\nmissing.k\n")
    warnings = []
    assert resolve_include_files([main], warnings) == [str(main)]
    assert len(warnings) == 1
    assert "missing.k" in warnings[0]


def test_resolve_finds_include_by_name_search(tmp_path):
    """Deck paths prepared on another machine: the file is found by name.

    Mirrors the Sato example: the *INCLUDE_PATH entry does not resolve from
    the selected file's folder, but the include file sits in a sibling
    folder of that folder and is found by the recursive name search.
    """
    proj = tmp_path / "proj"
    main = _write(
        proj / "Loadcases" / "main.k",
        "*INCLUDE_PATH\n../../model/\n*INCLUDE\nparts.k\n",
    )
    parts = _write(proj / "model" / "sub" / "parts.k", "*PART\nRib\n 1 1 1\n")
    warnings: list = []
    details: list = []
    assert resolve_include_files([main], warnings, details) == [str(main), str(parts)]
    assert warnings == []
    assert details[0]["entry"] == "parts.k"
    assert details[0]["file"] == str(parts)
    assert details[0]["searched"] is True


def test_resolve_searches_included_folders_for_nested_includes(tmp_path):
    """Includes of an included file are searched inside its folder tree."""
    proj = tmp_path / "proj"
    main = _write(proj / "main.k", "*INCLUDE\na.k\n")
    a = _write(proj / "model" / "a.k", "*INCLUDE\nb.k\n")
    b = _write(proj / "model" / "sub" / "b.k", "*PART\nRib\n 1 1 1\n")
    assert resolve_include_files([main]) == [str(main), str(a), str(b)]


def test_resolve_details_records_found_and_missing(tmp_path):
    deck = tmp_path / "deck"
    found = _write(deck / "found.k", "*PART\nRib\n 1 1 1\n")
    main = _write(deck / "main.k", "*INCLUDE\nfound.k\n*INCLUDE\ngone.k\n")
    warnings: list = []
    details: list = []
    assert resolve_include_files([main], warnings, details) == [str(main), str(found)]
    assert len(details) == 2
    assert details[0]["entry"] == "found.k"
    assert details[0]["file"] == str(found)
    assert details[0]["referenced_by"] == str(main)
    assert details[0]["searched"] is False
    assert details[1]["entry"] == "gone.k"
    assert details[1]["file"] is None
    assert len(warnings) == 1


def test_resolve_preserves_selection_order(tmp_path):
    one = _write(tmp_path / "one.k", "*KEYWORD\n")
    two = _write(tmp_path / "two.k", "*KEYWORD\n")
    assert resolve_include_files([two, one]) == [str(two), str(one)]


def test_resolved_files_parse_with_read_keywords(tmp_path):
    main = _write(
        tmp_path / "main.k",
        "*KEYWORD\n*DATABASE_HISTORY_NODE_ID\n 1090010HE-Head-CoG\n*INCLUDE\nparts.k\n",
    )
    _write(tmp_path / "parts.k", "*PART\nRib_left\n 1 1 1\n")
    files = resolve_include_files([main])
    cards_per_file = [read_keywords(file) for file in files]
    assert any(
        "*DATABASE_HISTORY_NODE_ID" in card for card in cards_per_file[0]
    )
    assert any(card.startswith("*PART") for card in cards_per_file[1])


def test_merge_keyword_cards_without_collisions():
    merged = merge_keyword_cards(
        [{"*PART_1": ["a"]}, {"*ELEMENT_SHELL_1": ["b"]}]
    )
    assert merged == {"*PART_1": ["a"], "*ELEMENT_SHELL_1": ["b"]}


def test_merge_keyword_cards_bumps_counter_on_collision():
    merged = merge_keyword_cards(
        [{"*PART_1": ["a"]}, {"*PART_1": ["b"]}, {"*PART_1": ["c"]}]
    )
    assert merged == {
        "*PART_1": ["a"],
        "*PART_2": ["b"],
        "*PART_3": ["c"],
    }


def test_merge_keyword_cards_preserves_prefix_without_numeric_suffix():
    merged = merge_keyword_cards([{"*ELEMENT_SHELL": ["a"]}, {"*ELEMENT_SHELL": ["b"]}])
    assert merged == {"*ELEMENT_SHELL": ["a"], "*ELEMENT_SHELL_2": ["b"]}


def test_merge_keyword_cards_keeps_downstream_prefix_matching(tmp_path):
    first = read_keywords(str(_write(tmp_path / "a.k", "*PART\nRib\n 1 1 1\n")))
    second = read_keywords(str(_write(tmp_path / "b.k", "*PART\nRail\n 2 1 1\n")))
    merged = merge_keyword_cards([first, second])
    part_cards = [card for card in merged if card.startswith("*PART")]
    assert len(part_cards) == 2
