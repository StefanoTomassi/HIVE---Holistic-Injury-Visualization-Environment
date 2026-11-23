"""Bundled example results ("Reference run"), so the GUI can be tried without a simulation."""

from pathlib import Path

from restraint_system_analysis.hbm import HbmResults

EXAMPLE_DIR = Path(__file__).resolve().parent / "example_results"
EXAMPLE_LABEL = "Reference run"


def example_results() -> HbmResults:
    """Return the pre-computed reference-run results (HBM + seatbelt) shipped with HIVE."""
    from restraint_system_analysis.project_results import load_results

    try:
        return load_results(EXAMPLE_DIR)
    except FileNotFoundError:
        raise FileNotFoundError(f"Example results missing in {EXAMPLE_DIR}") from None
