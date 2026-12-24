"""Run the restraint-system analyses of one simulation in a single pass.

The HBM injury criteria and the seatbelt measurements share one object and
one criteria definition file, one ``CriteriaController`` run and one
``DataVisualizationController`` per region, so ``binout*`` is read as few times
as possible. All computation happens here, in Python on the user's computer;
the GUI only draws the results.
"""

import json
from dataclasses import asdict
from pathlib import Path
from typing import Optional, Sequence, Tuple

from restraint_system_analysis import progress, sampling
from restraint_system_analysis.context import AnalysisPlan, CriterionStatus, SimulationFiles
from restraint_system_analysis.dynasaur_speedups import (
    elout_needs,
    elout_part_ids,
    limit_elout,
)
from restraint_system_analysis.hbm import (
    DERIVED_CSV,
    STATUS_JSON,
    HbmResults,
    compute_derived,
    read_criteria_values,
    run_criteria,
    run_visualizations,
    write_definitions,
    write_derived_csv,
)
from restraint_system_analysis.hbm_criteria import (
    AIRBAG,
    BELT,
    LOADS,
    LOWER,
    QUALITY,
    CriteriaBundle,
    build_all,
)
from restraint_system_analysis.hbm_model import load_hbm_dictionary, read_hbm_model
from restraint_system_analysis.project_results import (
    ANALYSIS_VERSION,
    fingerprint,
    record_in_project,
    record_kept_ligaments,
)


#: Statuses that the load cells (secforc) or the neck inverse dynamics replace.
LOAD_CELL_STATUSES = ("Nij / neck forces", "Femur axial force", "Lumbar forces")


def _occupant(model, dictionary) -> dict:
    """Which human body model the run uses: the dictionary's model name and the
    HBM main file found among the includes (e.g. ``vivaplus-50M_out.key``)."""
    from fnmatch import fnmatch

    pattern = str(dictionary.get("hbm_main_file_glob", ""))
    files = [inc.path.name for inc in model.files
             if pattern and fnmatch(inc.path.name.lower(), pattern.lower())]
    return {"model": str(dictionary.get("model", "")), "file": files[0] if files else ""}


def _labels(belt_dictionary) -> dict:
    """Display labels of the belt roles used in this analysis (stored with the
    results, so the page never shows another model's names)."""
    out = {}
    for section in ("belt_elements", "sliprings", "retractors", "contacts"):
        for role, entry in dict((belt_dictionary or {}).get(section, {})).items():
            out[role] = {"label": str(entry.get("label", role)),
                         "sensor": str(entry.get("sensor", ""))}
    return out


def _neck_nodes(model, dictionary) -> dict:
    """History nodes the neck loads need: OC left/right, head CoG, head sensor."""
    roles = dictionary.get("nodes", {})
    nodes = {key: model.nodes.get(str(roles.get(name, "")))
             for key, name in (("oc_left", "oc_left"), ("oc_right", "oc_right"),
                               ("head_cog", "head_accel_global"),
                               ("head_sensor_local", "head_cog_local"))}
    return {k: v for k, v in nodes.items() if v is not None}


def _neck_and_load_cells(files, model, dictionary, output_dir, derived, results, statuses):
    """Nij (measured or calculated) and femur/lumbar peaks; updates ``derived``.

    Returns the new statuses; the 'needs a load cell' statuses they replace are
    removed from ``statuses``."""
    from restraint_system_analysis import neck_loads

    nodes = _neck_nodes(model, dictionary)
    prefix = str(dictionary.get("head_part_prefix", "HE-"))
    head_parts = [pid for name, pid in model.parts.items() if name.startswith(prefix)]
    d3hsp = Path(files.simulation_dir) / "d3hsp"
    try:
        values, results.neck_loads_csv, notes = neck_loads.assess_neck_loads(
            results.region_csvs.get(LOADS), d3hsp if d3hsp.is_file() else None,
            nodes, head_parts, model.files, output_dir)
    except Exception as error:  # optional: report it, keep the other results
        values, notes = {}, [f"could not compute: {type(error).__name__}: {error}"]
    derived.update(values)
    found = {"Nij / neck forces": "Nij" in values,
             "Femur axial force": "femur_left_peak_force" in values,
             "Lumbar forces": "lumbar_peak_force" in values}
    statuses[:] = [s for s in statuses if not (s.name in found and found[s.name])]
    new = []
    if found["Nij / neck forces"]:
        method = ("measured (upper-neck load cell)" if values["Nij_method_measured"][2]
                  else "calculated from head motion (indicative)")
        new.append(CriterionStatus("Nij / neck forces", "NECK", True, method))
    elif notes:
        statuses[:] = [s for s in statuses if s.name != "Nij / neck forces"]
        new.append(CriterionStatus("Nij / neck forces", "NECK", False, "; ".join(notes)))
    for name in ("Femur axial force", "Lumbar forces"):
        if found[name]:
            new.append(CriterionStatus(name, "LOWER", True, "measured (load cell)"))
    return new


def run_restraint_analysis(files: SimulationFiles,
                           plan: AnalysisPlan = AnalysisPlan(),
                           regions: Optional[Sequence[str]] = None) -> HbmResults:
    """HBM injury criteria and seatbelt measurements for one run."""
    if files.main_keyword is None:
        raise ValueError("A main keyword file is required for the restraint analysis.")
    if not list(files.simulation_dir.glob("binout*")):
        raise FileNotFoundError(f"No binout* files in {files.simulation_dir}")

    progress.update(0.02, "Resolving *INCLUDE files and reading the HBM model")
    dictionary = load_hbm_dictionary()
    model = read_hbm_model(files.main_keyword, files.model_dirs, dictionary)
    if model.missing_includes:
        print("Warning: include files not found: " + ", ".join(model.missing_includes))

    bundle = CriteriaBundle()
    knee_strands = []
    if plan.hbm:
        from restraint_system_analysis import knee_ligaments, neck_loads

        bundle.extend(build_all(model, dictionary, regions,
                                elout_part_ids(files.simulation_dir)))
        # nodout/secforc channels of the neck loads and load cells, read by Dynasaur
        # load-cell section IDs as the run used them (with the include offset or not)
        sections = neck_loads.section_ids(
            model.files, neck_loads.run_section_ids(files.simulation_dir))
        bundle.extend(neck_loads.build_load_requests(_neck_nodes(model, dictionary), sections))
        knee_strands = knee_ligaments.find_strands(model, dictionary)
        bundle.extend(knee_ligaments.build_knee_ligaments(knee_strands))

    belt_dictionary = None
    belt_system = None
    belt_hardware = None
    belt_sections = []
    if plan.seatbelt:
        from restraint_system_analysis import seatbelt

        progress.update(0.10, "Reading the seatbelt, retractor and slip rings")
        belt_dictionary = seatbelt.load_belt_dictionary()
        belt_system = seatbelt.read_belt_system(model.files)
        has_sbtout = seatbelt.run_has_sbtout(files.simulation_dir)
        from restraint_system_analysis.belt_hardware import read_belt_hardware

        belt_hardware = read_belt_hardware(model.files, belt_dictionary)
        bundle.extend(seatbelt.build_seatbelt(model, belt_dictionary, has_sbtout, belt_system))
        belt_sections = seatbelt.belt_sections(belt_system, model.files, belt_dictionary)
        bundle.extend(seatbelt.build_belt_extras(belt_system, model.files, belt_dictionary,
                                                 has_sbtout, belt_hardware, belt_sections))

    airbag_names = []
    if plan.airbag:
        from restraint_system_analysis import airbag

        airbag_bundle, airbag_objects = airbag.build_airbag(model.files, belt_dictionary)
        bundle.extend(airbag_bundle)
        airbag_names = list(airbag_objects)

    if plan.quality:
        from restraint_system_analysis import quality

        bundle.extend(quality.build_quality(model, dictionary))

    energy_contacts = []
    if plan.hbm:
        from restraint_system_analysis import occupant_energy

        energy_bundle, energy_contacts = occupant_energy.build_occupant_energy(model, dictionary)
        bundle.extend(energy_bundle)

    progress.update(0.15, "Writing Dynasaur object and criteria definitions")
    output_dir = files.resolved_output_dir
    output_dir.mkdir(parents=True, exist_ok=True)
    definition_dir = files.resolved_definition_dir
    object_def, criteria_def = write_definitions(bundle, definition_dir)

    from core.io.dynasaur_compat import enable_rcforc_resultant_force
    enable_rcforc_resultant_force()
    # Decode only the elout parts (and stresses) this run's criteria use.
    elout_parts, elout_stress = elout_needs(
        bundle.objects, list(bundle.criteria) + [v.definition for v in bundle.visualizations])
    limit_elout(elout_parts, elout_stress)

    results = HbmResults(output_dir=output_dir)
    criteria_csv, criteria_failures = run_criteria(
        bundle, object_def, criteria_def, files.data_source, output_dir)
    results.criteria_csv = criteria_csv
    results.region_csvs, viz_failures = run_visualizations(
        bundle, object_def, files.data_source, output_dir, definition_dir)

    progress.update(0.92, "Computing chest deflection, rib risk, belt and limiter values")
    criteria_values = read_criteria_values(criteria_csv)
    derived = compute_derived(bundle, results.region_csvs, criteria_values) if plan.hbm else {}
    statuses = list(bundle.statuses)
    if plan.seatbelt and belt_dictionary is not None:
        from restraint_system_analysis import seatbelt

        derived.update(seatbelt.compute_belt_derived(
            results.region_csvs.get(BELT), belt_dictionary,
            belt_hardware.firing_time if belt_hardware else None))
        try:
            derived.update(seatbelt.assess_belt_extras(
                results.region_csvs.get(BELT), files.simulation_dir, output_dir,
                belt_dictionary, belt_hardware, belt_system))
            derived.update(seatbelt.assess_belt_sections(
                results.region_csvs.get(BELT), belt_sections, belt_dictionary, output_dir))
            layout = seatbelt.belt_layout(belt_system, model.files, belt_dictionary,
                                          belt_hardware, belt_sections)
            if layout:
                (output_dir / seatbelt.BELT_LAYOUT_JSON).write_text(
                    json.dumps(layout), encoding="utf-8")
        except Exception as error:  # optional: report it, keep the other results
            statuses.append(CriterionStatus(
                "Belt anchor forces / fabric energy", BELT, False,
                f"could not compute: {type(error).__name__}: {error}"))
    if plan.airbag and airbag_names:
        from restraint_system_analysis import airbag

        progress.update(0.94, "Airbag pressure, volume and contact forces")
        try:
            airbag_values, airbag_statuses = airbag.assess_airbags(
                results.region_csvs.get(AIRBAG), output_dir, airbag_names)
            derived.update(airbag_values)
            statuses.extend(CriterionStatus(name, airbag.REGION, ok, reason)
                            for name, ok, reason in airbag_statuses)
        except Exception as error:  # optional: report it, keep the other results
            statuses.append(CriterionStatus(
                "Airbags", "AIRBAG", False,
                f"could not compute: {type(error).__name__}: {error}"))
    if plan.quality:
        from restraint_system_analysis import quality

        derived.update(quality.compute_quality(results.region_csvs.get(QUALITY)))
    if plan.hbm:
        from restraint_system_analysis import knee_ligaments, neck_ligaments

        knee, knee_status = knee_ligaments.assess_knee_ligaments(
            results.region_csvs.get(LOWER), knee_strands, output_dir)
        derived.update(knee)
        statuses.append(knee_status)
        try:
            from restraint_system_analysis import body_layout

            body_layout.write_body_layout(
                body_layout.build_body_layout(model, dictionary, knee_strands), output_dir)
        except Exception as error:  # only the sketches need it
            print(f"Warning: no body sketches: {type(error).__name__}: {error}")
        progress.update(0.95, "Reading neck ligament strain (elout, else d3plot)")
        try:
            ligaments, results.ligament_csv, ligament_status = (
                neck_ligaments.assess_neck_ligaments(
                    files.simulation_dir, model, dictionary, output_dir,
                    files.run_folder))
            derived.update(ligaments)
        except Exception as error:  # optional: report it, keep the other results
            ligament_status = CriterionStatus(
                "Neck ligament strain", "NECK", False,
                f"could not read the ligament strain: {type(error).__name__}: {error}")
        statuses.append(ligament_status)
        record_kept_ligaments(files, ligament_status.available)

        progress.update(0.97, "Computing neck loads and Nij")
        statuses.extend(_neck_and_load_cells(files, model, dictionary, output_dir, derived,
                                             results, statuses))

    crash_start = None
    try:
        from restraint_system_analysis import airbag, run_settings, seatbelt

        settings = run_settings.read_run_settings(
            model.files, belt_dictionary or seatbelt.load_belt_dictionary(), belt_hardware,
            airbag.read_airbags(model.files))
        crash_start = run_settings.crash_start(settings)
        run_settings.write_run_settings(settings, output_dir)
    except Exception as error:  # only the Simulation tab needs it
        print(f"Warning: no simulation settings: {type(error).__name__}: {error}")
    if plan.hbm:
        from restraint_system_analysis import occupant_energy

        progress.update(0.98, "Splitting the occupant's energy between belt, airbag, seat, ...")
        try:
            energy, energy_status = occupant_energy.assess_occupant_energy(
                results.region_csvs, files.simulation_dir, model, dictionary,
                belt_dictionary, energy_contacts, output_dir, crash_start)
            derived.update(energy)
        except Exception as error:  # optional: report it, keep the other results
            energy_status = CriterionStatus(
                occupant_energy.STATUS_NAME, LOADS, False,
                f"could not compute: {type(error).__name__}: {error}")
        statuses.append(energy_status)
    results.derived = {name: value for name, (_r, _u, value) in derived.items()}
    results.derived_csv = output_dir / DERIVED_CSV
    write_derived_csv(derived, results.derived_csv)

    for failure in criteria_failures + viz_failures:
        name = failure.split(":", 1)[0]
        if name.startswith((f"{LOADS}_", f"{AIRBAG}_")):
            continue  # optional outputs: their modules report what is missing
        statuses.append(CriterionStatus(name, "EVALUATION", False, failure))
    results.statuses = statuses
    results.status_json = output_dir / STATUS_JSON
    results.status_json.write_text(json.dumps({
        "main_keyword": str(files.main_keyword),
        "simulation_dir": str(files.run_folder or files.simulation_dir),
        "outputs_dir": str(files.simulation_dir),
        "model_dirs": [str(d) for d in files.model_dirs],
        "definition_dir": str(definition_dir),
        "hive_analysis_version": ANALYSIS_VERSION,
        "fingerprint": fingerprint(files.simulation_dir, files.run_folder),
        "analyses": asdict(plan),
        "hbm_offsets": asdict(model.offsets),
        "missing_includes": model.missing_includes,
        "occupant": _occupant(model, dictionary),
        "belt_labels": _labels(belt_dictionary),
        "statuses": [asdict(status) for status in statuses],
        "criteria": criteria_values,
        "derived": results.derived,
        "units": {name: unit for name, (_r, unit, _v) in derived.items()},
        sampling.STATUS_KEY: sampling.read_sample_periods(results.region_csvs),
    }, indent=2), encoding="utf-8")
    try:
        record_in_project(files)
    except Exception as error:  # metadata is a convenience, never fail the run
        print(f"Warning: could not record the run in the project: {error}")
    return results


def analyse_or_load(files: SimulationFiles,
                    plan: AnalysisPlan = AnalysisPlan()) -> Tuple[HbmResults, Optional[str]]:
    """Show stored results of this run if they still match, else run the analysis.

    With a study selected, the run's keys are copied to its HIVE folder and the
    outputs are written there (earlier outputs are kept in
    ``data/processed/_previous``). Returns ``(results, note)``; ``note`` tells
    the user where stored results came from or what HIVE noticed, ``None`` if
    there is nothing to say.
    """
    from restraint_system_analysis.project_results import (
        archive_previous,
        find_stored_results,
        in_working_folder,
        ligaments_to_keep,
    )

    if files.project_root is not None:
        progress.update(0.01, "Preparing the HIVE folder (copying the main and "
                              "environment keys)")
    files, notes = in_working_folder(files)
    if files.reuse_results and not ligaments_to_keep(files):
        progress.update(0.02, "Looking for earlier results of this run")
        stored = find_stored_results(files)
        if stored is not None:
            note = " ".join([stored.note] + notes)
            stored.results.note = note
            return stored.results, note
    archived = archive_previous(files)
    if archived is not None:
        notes.append(f"The earlier results were kept in {archived}.")
    results = run_restraint_analysis(files, plan)
    note = " ".join(notes) or None
    results.note = note
    return results, note


def main(argv: Optional[Sequence[str]] = None) -> None:
    """``python -m restraint_system_analysis.analysis [--rerun] [--study DIR] RUN_DIR MAIN_KEY [MODEL_DIR ...]``.

    ``--study DIR`` keeps keys and outputs in the HIVE study folder ``DIR``
    (``<workspace>/<study>``).
    """
    import sys

    args = list(argv if argv is not None else sys.argv[1:])
    rerun = "--rerun" in args
    args = [a for a in args if a != "--rerun"]
    study = None
    if "--study" in args:
        index = args.index("--study")
        study = Path(args[index + 1])
        del args[index:index + 2]
    if len(args) < 2:
        print("usage: python -m restraint_system_analysis.analysis [--rerun] "
              "[--study DIR] RUN_DIR MAIN_KEY [MODEL_DIR ...]")
        return
    files = SimulationFiles(simulation_dir=Path(args[0]), main_keyword=Path(args[1]),
                            model_dirs=tuple(Path(a) for a in args[2:]),
                            reuse_results=not rerun, project_root=study)
    results, note = analyse_or_load(files)
    if note:
        print(note)
    print(json.dumps(results.to_store(), indent=2))


if __name__ == "__main__":
    main()
