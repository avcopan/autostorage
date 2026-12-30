# Contributing to autostorage

Contributions are welcome: bug reports, documentation, and code.
For larger changes, please open an issue first to discuss the idea.

## Setup

1. Install [Pixi](https://pixi.prefix.dev/latest/installation/).
2. Fork and clone the repository.
3. In the clone, install the environments and the Git hooks:
   ```bash
   pixi install --all
   pixi run -e dev lefthook install
   ```

The project follows the [copier-pixi-python](https://github.com/avcopan/copier-pixi-python) template, whose README explains the tooling in more detail.

## Workflow

| task | what it does |
|---|---|
| `pixi run test` | Run the tests, including the doctests in `src/` |
| `pixi run test-lowest` | Run the tests with the lowest dependency versions allowed by `pyproject.toml` |
| `pixi run pre-commit` | Run every check that runs on commit: format, lint, types, import contracts, both test runs, and a clean-tree check |
| `pixi run pre-commit-check` | The same, without the tests |
| `pixi run docs-preview` | Build and preview the documentation site |
| `pixi run add <pkg>` | Add a run dependency to `pyproject.toml` |

To run a single test, call pytest in the `test` environment:
```bash
pixi run -e test pytest tests/test_models.py::TestGeometryRow
```

Coverage must stay at or above 80%.
Docstrings use the [Google style](https://google.github.io/styleguide/pyguide.html#38-comments-and-docstrings), with types taken from the annotations rather than repeated in `Args:` and `Returns:`.
Docstring examples run as doctests, so keep them working.

### Examples

The tests run every `examples/*.qmd`, without ORCA: the repository holds the output files of its jobs (the ones that `.gitignore` lets through), and an example runs ORCA only if they are missing.
After changing a job in an example, or moving to a new ORCA version, run the example again with ORCA on the `PATH` and commit its folder:

1. Run `pixi run examples-regen 04-goat` (several examples, or none for all of them): it reruns each example with ORCA, from an empty folder and database, and then runs `pixi run examples-clean`.
2. Run `pixi run test`, then commit the example folders.

The task stops unless ORCA is the version that `ORCA_VERSION` in `scripts/examples-regen.py` names (7.0.0), since the stored outputs record it; to move to a new version, change it there.
Examples that run ORCA on several cores (`04-goat`, `06-neb`) also need OpenMPI 4.1, which ORCA 7 is built against: for example, `pixi global install --environment openmpi "openmpi=4.1.*"` and `export OPI_MPI="$HOME/.pixi/envs/openmpi"`.

An example should check that `output.find_calculation` finds its stored jobs, so that it fails if the files are out of date.

The docs build runs the cells of the examples and of the user guide (`user_guide/*.qmd`), with the page's folder as the working directory (`Path.cwd()`; `__file__` isn't set), and the tests run them in the same way.
Write a code block as a `{python}` cell, and mark one that can't run, such as one that needs ORCA or a path of yours, with `#| eval: false`.

### Developing against local autogeom or protomol

To test changes to autogeom or protomol before they are released, put their repositories next to this one and run:
```bash
pixi run local start   # use ../autogeom and ../protomol
pixi run local stop    # use the released packages
```
`local start` switches on every `# local:true` line in `pixi.toml`; to use only one local package, comment the other line out again (never commit them switched on).
A local checkout's version must satisfy its bound in `pyproject.toml`.
`pixi run pre-commit` switches back to the released packages, so until the changes are released, use `pixi run pre-commit-local`.

## Design

### Rows and domain models

Every SQLModel table class has the `Row` suffix (`GeometryRow`, `CalculationRow`, …), even when there is no domain model of the same name.
Domain models, such as `autogeom.Geometry` and `IdentityAlgorithm`, keep the plain name.
This keeps imports unambiguous: a `GeometryRow` is a database row, and a `Geometry` is an in-memory object.
Where a domain model exists, the row extends it rather than wrapping it: `GeometryRow` subclasses `autogeom.Geometry`, so autogeom validates it and its functions accept it directly.

### Conversions and validation come from autogeom

Each conversion or validation rule for `Geometry` has exactly one home, in autogeom.
autostorage stores geometries but calls autogeom for their conversions and validation instead of reimplementing them.
For example, the built-in identity algorithms call `autogeom.inchi`, `autogeom.smiles`, and `autogeom.formula`.
If autostorage needs a conversion that autogeom lacks, add it to autogeom.

### Registries

Identity algorithms, model hash algorithms and property kinds are registered in memory (`IdentityAlgorithmRegistry` in `identity.py`, `ModelHashAlgorithmRegistry` in `model_hash.py`, `PropertyKindRegistry` in `property.py`) and mirrored by name into `IdentityAlgorithmRow`, `ModelHashAlgorithmRow` and `PropertyKindRow` when a `Database` is opened.
The registry holds the behavior (functions, dtypes), and the row only holds the name and its metadata.
Keep the registries alike: a frozen dataclass (the entries hold a callable and are never serialized), checked in `__post_init__`, with `register` and `get` class methods.

### Layers

Modules are layered, and a module may only import from the layers below it.
`pixi run imports` enforces this with the contract in `pyproject.toml`:

```
autostorage.gui                         (highest; optional, needs the `gui` extra; temporary)
autostorage.opi                         (optional, needs the `opi` extra)
autostorage.database
autostorage.events
autostorage.query
autostorage.property | autostorage.identity | autostorage.model_hash
autostorage.models
autostorage.domain
autostorage.types                       (lowest)
```
