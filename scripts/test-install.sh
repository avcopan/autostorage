#!/usr/bin/env bash
# Run the README example with what `pip install autostorage` gives: the built wheel and the
# newest dependencies from PyPI that pyproject.toml allows, instead of those in pixi.lock.
set -euo pipefail

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

uv build --quiet --wheel --out-dir "$work/dist"
uv venv --quiet --no-project --python 3.13 "$work/venv"
uv pip install --quiet --refresh --python "$work/venv/bin/python" "$work"/dist/*.whl
awk '/^```python$/ {code=1; next} /^```$/ {code=0} code' README.md > "$work/readme.py"
test -s "$work/readme.py"  # the example was found

cd "$work"
venv/bin/python readme.py
