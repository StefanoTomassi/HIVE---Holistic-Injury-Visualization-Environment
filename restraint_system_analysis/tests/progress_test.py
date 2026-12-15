"""Progress state: step timer and notes inside a long step."""

import time

from restraint_system_analysis import progress
from restraint_system_analysis.hbm import _binout_size


def test_note_restarts_the_step_but_keeps_the_bar():
    progress.start("start")
    progress.update(0.18, "loading")
    time.sleep(0.05)
    assert progress.snapshot()["step_elapsed"] >= 0.04
    progress.note("strains of the shell elements")
    state = progress.snapshot()
    assert state["fraction"] == 0.18
    assert state["message"] == "strains of the shell elements"
    assert state["step_elapsed"] < 0.04
    progress.finish()


def test_note_is_ignored_without_a_running_analysis():
    progress.finish()
    progress.note("late note")
    assert progress.snapshot()["message"] == "Done"


def test_binout_size_counts_every_binout_file(tmp_path):
    (tmp_path / "binout0000").write_bytes(b"x" * 3_000_000)
    (tmp_path / "binout0000%001").write_bytes(b"x" * 2_000_000)
    (tmp_path / "d3hsp").write_bytes(b"x" * 9_000_000)
    assert _binout_size(str(tmp_path / "binout*")) == "5 MB"
