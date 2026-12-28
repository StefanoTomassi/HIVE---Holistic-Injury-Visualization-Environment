"""Unit tests for the automatic whiplash injury report."""

import numpy as np

from whiplash_analysis.injury_report import (
    Criterion,
    ReportData,
    build_html,
    contact_category,
    disc_contact_level,
    evaluate_contact_forces,
    evaluate_energies,
    evaluate_ligaments,
    evaluate_muscles,
    evaluate_segments,
    find_browser,
    generate_injury_report,
    map_beam_to_muscle,
)


def _criterion(name, value, criterion_type="injury"):
    return Criterion(
        area="Neck",
        criterion_type=criterion_type,
        name=name,
        dimension="dimensionless",
        value=value,
    )


def test_segments_detect_both_directions():
    time = np.array([0.0, 1.0, 2.0, 3.0])
    series = {
        "C1-C2": (time, np.array([0.0, -6.0, 0.0, 0.0])),  # below -5
        "C2-C3": (time, np.array([0.0, 0.0, 12.0, 0.0])),  # above 10
        "C3-C4": (time, np.array([0.0, 1.0, -1.0, 0.0])),  # within ROM
    }
    rom = {"C1-C2": (-5.0, 10.0), "C2-C3": (-5.0, 10.0), "C3-C4": (-5.0, 10.0)}
    results = {r.segment: r for r in evaluate_segments(series, rom)}
    assert results["C1-C2"].hyperextension
    assert not results["C1-C2"].hyperflexion
    assert results["C1-C2"].min_deg == -6.0
    assert results["C1-C2"].min_time_ms == 1.0
    assert results["C2-C3"].hyperflexion
    assert not results["C2-C3"].hyperextension
    assert not results["C3-C4"].exceeded


def test_segments_skip_unknown_labels():
    time = np.array([0.0, 1.0])
    series = {"OC-C1": (time, np.array([0.0, -99.0]))}
    assert evaluate_segments(series, {"C1-C2": (-5.0, 10.0)}) == []


def test_ligaments_over_lower_and_upper():
    parts = {
        "NE-ligaments-C7-T1-ISL-M": {"limits": {"lower": 54.3, "upper": 81.9}},
        "NE-ligaments-C2-C3-ALL-M": {"limits": {"lower": 25.8, "upper": 35.8}},
        "NE-ligament-C1-C2-ALL-L": 200710,  # no limits in the dictionary
    }
    criteria = [
        _criterion("NE-ligaments-C7-T1-ISL-M", 0.8826),  # over upper
        _criterion("NE-ligaments-C2-C3-ALL-M", 0.30),  # over lower only
        _criterion("NE-ligaments-C2-C3-ALL-M", 0.10),  # within limits
        _criterion("NE-ligament-C1-C2-ALL-L", 0.50),  # unevaluated
        _criterion("NE_C2_Inf_Disc_TB", 0.5, criterion_type="contact"),
    ]
    results, unevaluated = evaluate_ligaments(criteria, parts)
    assert unevaluated == 1
    by_name = {}
    for result in results:
        by_name.setdefault(result.name, []).append(result)
    isl = by_name["NE-ligaments-C7-T1-ISL-M"][0]
    assert isl.over_lower and isl.over_upper
    all_m = by_name["NE-ligaments-C2-C3-ALL-M"]
    assert all_m[0].over_lower and not all_m[0].over_upper
    assert not all_m[1].over_lower
    assert isl.strain_percent == 88.26


def test_muscle_mapping_and_severity():
    parts = {
        "NE-Muscle-Foo-L": {"area": 10.0},
        "NE-Muscle-Bar-R": {"area": 10.0},
    }
    assert map_beam_to_muscle("Muscle-Foo-L", parts) == "NE-Muscle-Foo-L"
    assert map_beam_to_muscle("-Muscle-Bar-R", parts) == "NE-Muscle-Bar-R"
    assert map_beam_to_muscle("Something-else", parts) is None

    time = np.array([0.0, 1.0, 2.0])
    # limit = 0.5e-3 GPa * 1000 * 10 mm2 = 5 N
    forces = {
        "Muscle-Foo-L": (time, np.array([0.0, 0.004, 0.0])),  # 4 N -> 0.8
        "Muscle-Bar-R": (time, np.array([0.0, 0.0, 0.020])),  # 20 N -> 4.0
    }
    results = {r.component: r for r in evaluate_muscles(forces, parts)}
    foo = results["NE-Muscle-Foo-L"]
    assert foo.max_force_N == 4.0
    assert foo.limit_N == 5.0
    assert foo.ratio == 0.8
    assert foo.severity == ""
    bar = results["NE-Muscle-Bar-R"]
    assert bar.ratio == 4.0
    assert bar.severity == "rupture"
    assert bar.peak_time_ms == 2.0


def test_contact_category_and_disc_level():
    assert contact_category("NE_C5_Inf_Disc_TB") == "discs"
    assert contact_category("NE_C1_L_Inf_Art_Cart_TB") == "articular"
    assert contact_category("head-rest-skin") is None
    assert disc_contact_level("NE_C5_Inf_Disc_TB") == "C5C6"
    assert disc_contact_level("NE_C7_Sup_Disc_TB") == "C7T1"
    assert disc_contact_level("NE_C1_L_Inf_Art_Cart_TB") is None


def test_contact_forces_against_limits():
    criteria = [
        _criterion("NE_C5_Inf_Disc_TB", 0.5, criterion_type="contact"),  # 500 N
        _criterion("NE_C1_L_Inf_Art_Cart_TB", 2.0, criterion_type="contact"),
        _criterion("head-rest-skin", 1.0, criterion_type="contact"),
    ]
    series = {
        "C5_Inf_Disc_TB_NE_C5_Inf_Disc_TB_resultant_force": (
            np.array([0.0, 1.0]),
            np.array([0.1, 0.5]),
        )
    }
    results = evaluate_contact_forces(
        criteria,
        series,
        facet_load_limit_N=9000.0,
        disc_force_limits_N={"C5C6": 391.0},
    )
    assert len(results) == 2  # head-rest-skin is not facet/disc
    disc = next(r for r in results if r.category == "discs")
    assert disc.max_force_N == 500.0
    assert disc.limit_N == 391.0
    assert disc.ratio > 1.0
    assert disc.peak_time_ms == 1.0
    facet = next(r for r in results if r.category == "articular")
    assert facet.limit_N == 9000.0
    assert facet.peak_time_ms is None


def test_energies_use_final_value_like_dashboard():
    time = np.array([0.0, 1.0, 2.0])
    energies = {"IVDC2C3": (time, np.array([0.0, 5.0, 2.0]))}
    categories = {
        "intervertebral disc bodies": {
            "IVDC2C3": {"limits": {"energy": 3.7}}
        }
    }
    results = evaluate_energies(energies, categories)
    assert len(results) == 1
    # Final value (2.0 J) is compared, not the peak (5.0 J).
    assert results[0].final_energy_J == 2.0
    assert results[0].ratio < 1.0
    assert results[0].kind == "intervertebral disc body"


def test_build_html_notes_and_logo_opacity():
    data = ReportData(
        run_name="run",
        simulation_dir="C:/sim",
        generated="2026-01-01 00:00",
        logo_svg="<svg></svg>",
        font_faces="/* fonts */",
        segments=[],
        ligaments=[],
        ligaments_unevaluated=0,
        muscles=[],
        contact_forces=[],
        energies=[],
        segment_plot=None,
        ligament_plot=None,
        muscle_plot=None,
        contact_plot=None,
        energy_plot=None,
    )
    html = build_html(data)
    assert "opacity: 0.6" in html
    assert "No segment exceeded its range of motion." in html
    assert "No ligament exceeded its strain limits." in html
    assert "No muscle exceeded its injury limit." in html
    assert "No articular process or intervertebral disc" in html
    assert "Poppins" in html


def test_find_browser_prefers_explicit_existing(tmp_path):
    fake = tmp_path / "browser.exe"
    fake.write_bytes(b"")
    assert find_browser(fake) == fake


def test_generate_injury_report_without_csvs_returns_none(tmp_path):
    assert generate_injury_report(tmp_path) is None
