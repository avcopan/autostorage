# CLAUDE.md

autostorage is a SQLModel/SQLAlchemy persistence layer for computational chemistry workflow data, built on autogeom.
Read `CONTRIBUTING.md` for the workflow, the design rules (the `Row` suffix, conversions and validation from autogeom, the import layers), and the docstring conventions.
If `~/code/home` exists, then before naming a domain concept, committing, or opening a PR, run `git -C ~/code/home fetch` and read the team's current rules there: `git -C ~/code/home show origin/main:GLOSSARY.md` for terms, and `origin/main:AGENTS.md`, "Working together", for commits and PRs.
The user guide is in `user_guide/`, and `.claude/skills/` comes from the copier template.
`.claude/skills/sqlmodel` and `.agents/skills/sqlmodel` link to the official SQLModel skill inside the installed package, so run `pixi install` first; after a Python upgrade, repair them with `pixi run uvx library-skills --yes --claude`.

## Commands

- Run everything through Pixi (`pixi run <task>`, or `pixi run -e test python ...`).
  autogeom and the other dependencies are only installed in the Pixi environments, not in the system Python.
- `pixi run pre-commit` runs all checks. A single test: `pixi run -e test pytest tests/test_models.py::TestGeometryRow::test_name`.
- Tests are grouped into `Test*` classes by the row or function under test.

## Behavior that isn't obvious from the models

`events.py` binds SQLAlchemy ORM event listeners to `AutostorageSession`, the session type that `Database.session()` returns:
- `GeometryRow.hash` is set to `geometry_hash()` (SHA-256 of symbols, coordinates, charge, spin) on insert and update; its unique index rejects storing an equal geometry twice with an `IntegrityError`.
- `IdentityRow.value_hash` is set to `identity_value_hash()` (SHA-256 of `value`) on insert and update. Identities are unique by `(algorithm_name, value_hash)`, and `value` is unindexed text (canonical graphs are long), so look identities up by the hash.
- Opening a `Database` seeds `IdentityAlgorithmRow`, `ModelHashAlgorithmRow` and `PropertyKindRow` from their in-memory registries.
- Before a flush, property values are shape-checked and cast to their kind's dtype, and a stationary point marked valid must have a Hessian.
- A non-pseudo stationary point's `is_validated` is set on flush to whether every Hessian of its geometry has `order` negative eigenvalues (`autogeom.vib.stationary_point_order`). A mismatch resets it with a `StationaryOrderWarning`. It is rechecked when the point or a Hessian of its geometry is added, changed, or deleted.
- New stationary points get an `IdentityRow` for every algorithm in `IdentityAlgorithmRegistry` (`identity.py`; regenerated when the geometry or `order` changes). Failing algorithms are skipped with an `IdentityGenerationWarning`, and ones restricted by `orders` (InChIs and SMILES) are skipped when `algorithm.applies_to(order)` is `False`.
  The graph algorithms gate on the graph type, not the order: a species graph gives a species value at any order, a reaction graph a TS's.
  A point's graph is a `GraphAssignmentRow` (table `graph_assignment`; ADR `docs/adr/0001-assigned-graphs.md`), added to the session like any other row; its `graph` column stores protomol JSON (`GraphTypeDecorator`). Assignments are never edited. Before a flush, one listener (`resolve_graphs_and_identities_before_flush`) runs the order-dependent steps in turn: it perceives missing assignments, sets the current ones, verifies them (structural errors raise), then adds the identities. A new point, or one whose geometry or order changed, with no assignment gets a perceived one (`source=PERCEIVED`; `protomol.from_geometry`, with the autostorage version), at any order; a failed perception is one with `graph=None`, `check=INCONSISTENT` and the error under `check_details["perception"]`, and warns; a point whose current assignment is one is perceived again when its geometry or order changes. A point's last-added new caller assignment gets `is_current=True` and its others `False`, and a new perceived one becomes current if the point has none or its current one is a failed perception (a partial unique index allows one current assignment per point); `stp.graph` is read-only, the current assignment's graph or `None`. The verification raises a `ValueError` for a new assignment, or the current one of a point whose geometry or order changed, whose symbols aren't the geometry's in order (for a changed geometry, the message says to store it as a new point instead), or that is a reaction graph on an order-0 point.
  The built-in `pm_low_t@0` (kind `low_t_stereoisomer`) is the canonical JSON of `protomol.with_parities(protomol.low_t(gra), geo)`, for a reaction graph made `protomol.transition_state`, with its `atom_map`.
  The built-in `amchi_low_t@0` (kind `low_t_stereoisomer`) is amchi's direction-free AMChI (`canonical_string(..., directed=False)`: a TS ends in `/r2`, so a TS and its reverse share it), computed from the passed graph's bonds; amchi's `AmchiError` is one of the errors that skip an identity with a warning.
  `pm_conn@0` (kind `isomer`) is the stereo-free one. Both protomol ones put a reaction graph in its canonical direction (`protomol.canonical_direction`), so values are direction-free; nothing reads a graph back out of an identity value.
  Algorithms registered with `uses_graph=True` get the current assignment's graph (the others get `None`), and their links record it (`IdentityStationaryLink.graph_assignment_id`). A current assignment with no graph skips them. A saddle point's perceived graph is a species graph, so it gets species values (a conformational saddle point). `query.stationary_points(graph_source=...)` selects by the current assignment's source.
  A stored point given a new current assignment has just its `uses_graph` links regenerated; a geometry or order change regenerates all of them from the current assignment.
- An identity function returns a `str` or an `IdentityResult(value, atom_map=None, cache=None)`; `atom_map` and `cache` go on the point's link (`atom_map`, `algorithm_cache`). Before a flush, a new or changed link's `atom_map` must be a permutation of the point geometry's atoms: a bad one from an algorithm warns and skips that identity, and one written directly raises a `ValueError`.
- New `ModelRow`s get a `ModelHashRow` for every algorithm in `ModelHashAlgorithmRegistry` (`model_hash.py`) that `applies_to(program)`, and are rehashed when `program`, `method`, `basis` or `keywords` change (reassign `keywords` after a nested edit). Failing, empty or too-long (255+ characters) hashes are skipped with a `ModelHashGenerationWarning`. There is no backfill.
- `GeometryRow.get_or_create` and `ModelRow.get_or_create` share rows without flushing. A model is reused only if every field is equal, but a query's `level` matches by `exact_hash`, which ignores `program_version`.
- A stage is a multiset: `StageStationaryLink.count` says how many times its point occurs (A + A is one link, count 2). A new or changed stage must have a point, and a TS stage exactly one, with count 1. `StageRow.stationaries` and `StationaryPointRow.stages` are read-only; write `stationary_links`, or use `StageRow.from_points`. Deleting a point deletes its links but keeps its stages, even if they become empty.
- `StageRow.hash` is set to `stage_hash()` (SHA-256 of `is_ts` and the sorted (point ID, count) pairs) on flush, for new stages and stages whose links or `is_ts` changed; its unique index rejects storing the same stage twice. Share stages with `StageRow.get_or_create`, which finds a pending or stored match. A stage that loses a point because the point was deleted keeps its old hash.
- `StepRow` stage IDs are sorted (`stage_id1 <= stage_id2`; equal stages are a self-reaction, e.g. a conformational TS between copies of one point, and must have a TS stage: a barrierless A → A raises a `ValueError`), and `is_barrierless` must match whether there is a transition-state stage.
- A step must be balanced: its stages (TS stage included) have the same element counts and total charge, summed over points times counts. Spin is not checked (steps may be spin-forbidden). It is checked for new or changed steps and the steps of changed stages.
- A trajectory's `ndim` is inferred from its geometry indices if unset.
- Trajectory axes (`TrajectoryAxisRow`) are validated, and missing `GeometryTrajectoryLink.values` of distance/angle/dihedral axes are measured with autogeom (quantities are converted to the axis's units).

Nothing commits automatically: call `session.commit()`.
Arrays are stored zlib-compressed by `CompressedArrayTypeDecorator` (float64, but float32 for Hessians), and `IdentityStationaryLink.algorithm_cache` and `IdentityRow.algorithm_cache` as zlib-compressed JSON by `CompressedJSONTypeDecorator`.
Deleting a row deletes its link rows and the data that needs it (a model's calculations and hash links; a geometry's or calculation's properties and stationary points; a point's identity and stage links and graph assignments; a stage's links; a calculation's validations), but not geometries, stages, steps, identities, or model hashes.
Identities and stages are reached through link rows (`StationaryPointRow.identity_links`, `IdentityRow.stationary_links`; `StationaryPointRow.stage_links`, `StageRow.stationary_links`); removing a link from either list deletes it.

## Style

Keep docstrings and comments short: one-line summaries where possible, without restating what a name or type hint already says.
