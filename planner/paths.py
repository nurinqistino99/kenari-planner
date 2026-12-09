"""Find the factory-sim folder next to this project.
Accepts both layouts that happen when a zip is extracted:
    capstone_project/factory-sim/app/...
    capstone_project/factory-sim/factory-sim/app/...
Override with the SIM_DIR environment variable."""
import os

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def _is_sim_dir(path):
    return os.path.isfile(os.path.join(path, "app", "sim.py"))


def find_sim_dir(hint=None):
    candidates = []
    for base in (hint, os.getenv("SIM_DIR"), os.path.join(PROJECT_ROOT, "..", "factory-sim")):
        if base:
            candidates += [base, os.path.join(base, "factory-sim")]
    for c in candidates:
        if _is_sim_dir(c):
            return os.path.abspath(c)
    tried = "\n  ".join(os.path.abspath(c) for c in candidates)
    raise FileNotFoundError(f"factory-sim not found (looking for app/sim.py). Tried:\n  {tried}\n"
                            f"Set SIM_DIR or pass --sim-dir.")


def find_history_dir():
    """HISTORY_DIR env var if set, otherwise <factory-sim>/history."""
    if os.getenv("HISTORY_DIR"):
        return os.getenv("HISTORY_DIR")
    return os.path.join(find_sim_dir(), "history")