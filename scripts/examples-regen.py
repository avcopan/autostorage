#!/usr/bin/env python
"""Regenerate the ORCA output files of the examples with a local ORCA.

Usage: `pixi run examples-regen [EXAMPLE ...]`, e.g. `pixi run examples-regen 01-scf`.
With no arguments, every `examples/*.qmd` is rerun. Each example's folder and database
are deleted and its Python cells run in `examples/`, so ORCA runs again; then
`examples-clean` prepares the files for a commit.
"""

import re
import shutil
import subprocess
import sys
from pathlib import Path

from opi.execution.core import Runner

# The ORCA version of the stored outputs; every machine regenerates with this one
ORCA_VERSION = "7.0.0"

ROOT = Path(__file__).parents[1]
EXAMPLES = ROOT / "examples"

# Cell extraction as in tests/test_examples.py, which runs the cells the same way
_PYTHON_CELL = re.compile(r"^```\{python\}\n(.*?)^```", re.MULTILINE | re.DOTALL)
_NO_EVAL = re.compile(r"^#\| *eval: *false *$", re.MULTILINE)


def check_orca() -> None:
    """Exit unless OPI finds ORCA at the version of the stored outputs."""
    try:
        version = Runner().get_version()
    except (RuntimeError, FileNotFoundError) as err:
        sys.exit(f"ORCA not found ({err}): put ORCA {ORCA_VERSION} on the PATH.")
    if version is None:
        sys.exit("Could not read the ORCA version.")
    if str(version) != ORCA_VERSION:
        sys.exit(f"Found ORCA {version}, the examples need {ORCA_VERSION}.")


def example_paths(names: list[str]) -> list[Path]:
    """The `.qmd` files of the named examples, or of all of them."""
    if not names:
        return sorted(EXAMPLES.glob("*.qmd"))
    paths = [EXAMPLES / f"{name.removesuffix('.qmd')}.qmd" for name in names]
    if missing := [p.name for p in paths if not p.exists()]:
        sys.exit(f"No such example: {', '.join(missing)}")
    return paths


def regenerate(qmd: Path) -> None:
    """Delete the example's folder and database, and run its cells again."""
    print(f"--- {qmd.stem}", flush=True)  # noqa: T201
    folder = EXAMPLES / qmd.stem
    if folder.exists():
        shutil.rmtree(folder)
    # A stored job would be found again, and ORCA skipped
    (EXAMPLES / f"{qmd.stem}.db").unlink(missing_ok=True)
    cells = _PYTHON_CELL.findall(qmd.read_text())
    code = "\n".join(cell for cell in cells if not _NO_EVAL.search(cell))
    result = subprocess.run([sys.executable, "-c", code], cwd=EXAMPLES, check=False)  # noqa: S603
    if result.returncode != 0:
        sys.exit(f"{qmd.name} failed (`git restore examples/{qmd.stem}` undoes it).")


def main() -> None:
    """Check ORCA, rerun the examples, and clean their files."""
    paths = example_paths(sys.argv[1:])
    check_orca()
    for qmd in paths:
        regenerate(qmd)
    subprocess.run([ROOT / "scripts" / "examples-clean.sh"], check=True)  # noqa: S603
    print("Done: run `pixi run test`, then commit the example folders.")  # noqa: T201


if __name__ == "__main__":
    main()
