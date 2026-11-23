"""HIVE working folders: one study folder per study, one subfolder per simulation.

Typical use::

    from core.project import create_study, prepare_simulation
    study = create_study(r"D:\\HIVE_work", "Frontal belt study")
    report = prepare_simulation(study, r"D:\\runs\\02_reference",
                                r"D:\\runs\\02_reference\\ref_main.key",
                                model_dirs=[r"D:\\TestModel"])
    report.simulation.processed   # outputs of the analysis go here

Only the main key and the environment keys are copied; the human body model
and the LS-DYNA results stay where they are. Originals are never changed.
"""

from core.project.d3hsp_meta import read_d3hsp, record_run
from core.project.includes import include_tree, rewrite_includes, scan_includes
from core.project.layout import (
    SimulationFolder,
    StudyLayout,
    create_study,
    find_simulation_folder,
    list_studies,
)
from core.project.prepare import (PrepareReport, default_is_model_file, default_name,
                                  prepare_simulation)

__all__ = [
    "PrepareReport", "SimulationFolder", "StudyLayout", "create_study",
    "default_is_model_file", "find_simulation_folder", "include_tree", "list_studies",
    "default_name", "prepare_simulation", "read_d3hsp", "record_run", "rewrite_includes", "scan_includes",
]
