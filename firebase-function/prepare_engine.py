"""Stage the shared scheduling and input-normalization modules for Firebase."""
from pathlib import Path
from shutil import copyfile

ROOT = Path(__file__).resolve().parent
MODULES = (
    "coaching_coverage", "coaching_solver", "coverage_moves",
    "condition", "fitness", "load_data", "finals", "halfgame_planner", "integrate",
    "pairing_clusters", "referee_solver",
    "validation", "water_carriers", "zones",
)


def prepare():
    destination = ROOT / "functions" / "engine"
    destination.mkdir(exist_ok=True)
    # Older builds staged this adapter alongside the shared engine modules.
    (destination / "allocation_passes.py").unlink(missing_ok=True)
    for name in MODULES:
        module = f"{name}.py"
        copyfile(ROOT.parent / "scripts" / module, destination / module)


if __name__ == "__main__":
    prepare()
