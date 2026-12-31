# Changelog
All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]
### Added
- **A schema version in every database file**: `SCHEMA_VERSION` (1), stored as SQLite's `user_version`. `Database` raises the new `SchemaVersionError` for a file with another version, or from before files had one, and leaves it as it was; it used to fail with an SQL error, or not at all. `autostorage view` opens such a file with a warning.
- **The RDKit version of each identity**: `IdentityStationaryLink.rdkit_version`, set for every identity computed on flush, and `GraphAssignmentRow.rdkit_version`, set beside `autostorage_version` on perceptions and graph corrections. autostorage doesn't pin RDKit, and its canonical SMILES can change between releases.

### Changed
- **Renamed:** the settled identity algorithms are version 1: `rdkit_inchi@1`, `rdkit_inchi_conn@1`, `rdkit_smiles@1` and `hill_formula@1` (were `@0`; the values and the Python names are unchanged). `pm_conn@0`, `pm_low_t@0` and `amchi_low_t@0` stay provisional: their values may change without a new version.
- **Databases from before this release can't be opened**: rebuild them. There is no migration.
- **Invalid numbers are rejected**: on flush, a `ValueError` is raised for a geometry with NaN or infinite coordinates, or with two atoms less than 0.1 Å apart (`events.MIN_ATOM_DISTANCE`), and for a property value of any kind with NaN or infinite entries. They used to be stored.
- **A validation belongs to exactly one step**: `ValidationRow.step_id` is a required foreign key, and deleting a step, or removing a validation from `StepRow.validations`, deletes the validation. `ValidationRow.step` and `StepRow.validations` are used as before.
- **Stage roles are checked**: on flush, a step whose `stage_ts` isn't a TS stage, or whose `stage1` or `stage2` is one, raises a `ValueError`. It used to be stored.
- **A trajectory is ordered or not, never both**: adding an indexed geometry to a trajectory whose geometries have no index raises a `ValueError`, whether they are stored or added in the same flush. Changing a stored trajectory's `ndim` checks its geometries too.
- **Stored graph assignments can't be edited**: changing the graph, source, point, corrected assignment, versions or timestamp of one raises a `ValueError` on flush. Add a new assignment instead. `is_forced` can still be changed.

### Removed
- `StepValidationLink` and its table: use `ValidationRow.step_id`.

## [0.0.31] - 2026-12-30
### Added
- **A browser GUI**: `autostorage view my.db` searches a database read-only, by formula, SMILES, InChI, ID, method, basis or program. The results are pages of cards with filters: stationary points with a static 3D picture, their level of theory and energy, and reactions with their transition state. A structure's page keeps an interactive 3D view, or its graph in 2D, in sight beside cards of everything stored about it; a reaction's page draws its two sides beside the transition state, whose breaking and forming bonds are marked and compared with them. A raw view of every table shows references as readable labels. It needs the new `gui` extra (Streamlit), and `autostorage.gui` is not part of the Python API. `pixi run gui-demo-db demo.db` writes a demo database, and `--large` a big one.

### Fixed
- Requires sqlmodel < 0.0.53: with later releases, storing any geometry fails with `NOT NULL constraint failed: geometry.hash`, so a fresh `pip install autostorage` could not store one.

## [0.0.30] - 2026-12-18
### Added
- **Van der Waals complexes**: with protomol fragments, a minimum whose geometry has several fragments is perceived one neutral fragment at a time, with fragment spins that couple to the geometry's `spin` when exactly one assignment can (quartet CH3···O2: doublet CH3, triplet O2). When several can (doublet CH3···O2: singlet or triplet O2), perception fails as for any geometry: an `IdentityGenerationWarning`, and no graph identities. A caller who knows the fragments assigns the graph (`fragments=[protomol.Fragment(...), ...]`), as for a reactive saddle point.
- The examples are on the documentation site, with their output.
- The user guide's "Assigned graphs" explains graph sources, the current-assignment rule, the checks and what each records, graph corrections, forced assignments, and the assignment queries.
- `query.stationary_points(graph_source=...)` selects points by the source of their current assignment, e.g. saddle points whose graph is only perceived. `GraphSource.PERCEIVED` also matches a graph correction whose chain of `corrects` leads back to a perception, so it overlaps `CORRECTION`, never `CALLER`.
- `query.graph_assignments(check=..., is_corrected=..., source=...)` selects assignments by their check result, by whether another assignment corrects them, and by source, e.g. the inconsistent ones.

### Changed
- Requires protomol 0.0.8 (fragments, `geometry_mismatches`), pydantic >= 2.12 (protomol's floor) and sqlmodel >= 0.0.51 (sqlmodel 0.0.31 fails with pydantic 2.12: `list has no matching SQLAlchemy type`).
- **Renamed:** every identity algorithm name carries a version: `rdkit_inchi` is `rdkit_inchi@0`, `rdkit_inchi_conn` is `rdkit_inchi_conn@0`, `rdkit_smiles` is `rdkit_smiles@0` and `hill_formula` is `hill_formula@0` (the Python names `autostorage.rdkit_inchi`, … are unchanged). `@0` means not settled: the value may change without a new version.
- **Databases from before this release are unsupported**: graph JSON stored before protomol's fragments has none, so a disconnected graph no longer loads, and the identity names changed. Rebuild them; there is no migration. `pm_conn@0`, `pm_low_t@0` and `amchi_low_t@0` keep their names, although a disconnected graph's value changes (it now carries its fragments).
- **Perceived graph assignments**: a point stored without a graph assignment, at any order, gets one perceived from its geometry on flush (`source=GraphSource.PERCEIVED`, a first perception, correcting nothing, with `autostorage_version`), which becomes current, and its graph identities are computed from it and record it. It is checked like any other assignment, so it is normally `GraphCheck.CONSISTENT`, but never corrected. A saddle point gets a perceived species graph, and so its species' graph identities (it is a conformational saddle point); it used to skip the graph algorithms. A failed perception is a perceived assignment with no graph, marked `GraphCheck.INCONSISTENT` with the error under `check_details["perception"]`, and still warns; when the point's geometry or order changes, it is perceived again, and the new perception becomes current. The minimum's graph perceived on the fly, without an assignment, is gone.
- **Stereo graph corrections**: on flush, the current assignment of a point given a new one, or whose geometry or order changed, is checked against the geometry (`protomol.with_measured_parities`, at the graph's own stereo sites; a plain graph isn't checked). A disagreement marks it `GraphCheck.INCONSISTENT` with the flipped sites in `check_details["stereo"]`, and adds a graph correction (`source=GraphSource.CORRECTION`, `corrects` it, with `autostorage_version`) with those parities re-read; reacting slots and breaking and forming bonds are unchanged. The graph correction becomes current, and the graph identities follow it. An assignment that agrees is marked `GraphCheck.CONSISTENT`.
- **Connectivity check and graph corrections**: on flush, the connectivity check compares the current graph of a point given a new assignment, or whose geometry or order changed, with its geometry's bonds (`protomol.geometry_mismatches(...).connectivity`), at any order and for species and reaction graphs alike. A disagreement marks it `GraphCheck.INCONSISTENT`, with the non-empty fields under `check_details["connectivity"]` (`missing_bonds`, `extra_bonds`, `fragments`, `distant_reacting_bonds`, as lists). A bond within 0.1 of the cutoff (1.3 times the covalent-radius sum) agrees either way. On a minimum, a missing or extra bond adds a graph correction perceived from the geometry (`source=GraphSource.CORRECTION`, `corrects` it; without stereo if the graph had none), which becomes current, and the graph identities follow it. A forced assignment gets the graph correction too, which isn't made current: it stays current, the identities follow it, and its correction (left `UNCHECKED`) shows what the geometry supports. On a reaction graph, the breaking and forming bonds are left out of the bond comparison and count as bonds for the fragments, and one whose atoms are beyond 2 times the covalent-radius sum is listed under `distant_reacting_bonds`. A saddle point is only marked, never corrected: the geometry can't tell a wrong graph from a search that landed elsewhere. A minimum whose perception fails is only marked, with the error under `check_details["connectivity"]["error"]`: for example a charged geometry that splits (which fragment carries the charge isn't fixed), or a complex whose fragment spins fit more than one way. When a connectivity and a stereo correction would both apply, only the connectivity one is added; both findings mark the original.
- **One `check_details` layout**: each check records its findings under its own key, `"perception"`, `"connectivity"` or `"stereo"`, present only if it found something, and a key holding fields lists only the non-empty ones. An assignment that passes every check has empty `check_details`.
- **The full current-assignment rule**: a graph correction supersedes the assignment it corrects, unless that one is `is_forced` (still checked, marked and given its graph correction, but never superseded), and a new caller assignment always becomes current, over a graph correction too. The timestamp is a record only.
- A changed geometry keeps the point's current assignment, perceived ones included, so a new geometry whose symbols aren't the old one's, in order, raises a `ValueError` on flush that says to store it as a new stationary point instead.
- **One provenance version**: `GraphAssignmentRow.autostorage_version` (set on perceptions and graph corrections, `None` for caller assignments) replaces the `protomol_version` and `autogeom_version` columns released in 0.0.29. autostorage pins its own libraries, so its version fixes theirs; external programs (e.g. ORCA) still record their own versions. Databases are rebuilt, not migrated.
- The flush steps that set the current graph assignments, check them and add identities run in one listener, `resolve_graphs_and_identities_before_flush`, in that order (they were `set_current_graph_assignments_before_flush`, `verify_graph_assignments_before_flush` and `add_registry_identities_before_flush`).

### Fixed
- The code of the user guide runs, and the tests run it, as they run the examples. The example under "Assigned graphs" was missing the stationary point's calculation.

## [0.0.29] - 2026-12-16
### Added
- **`autostorage.opi`**, for the ORCA Python interface, with the new optional dependency `autostorage[opi]` (`orca-pi>=3.0.0,<4`). `autostorage` itself doesn't import it.
  - `output.calculation` adds a finished single point, gradient, Hessian or optimization job to a session, as a `CalculationRow` with its geometries, energies, gradients, Hessians, input text and ORCA version. The `ModelRow` is read from the job's input file. A job that is already stored isn't added again.
  - `output.calculation` also stores relaxed scans of one distance, angle or dihedral, as a trajectory of the optimized points with their energies. See the new example "Logging a Dihedral Scan".
  - `output.find_calculation` looks a job up by its input and starting geometry, to skip running it again.
  - `structure.from_geometry` converts a geometry to an OPI structure, and `structure.geometry` converts one back, reusing an equal geometry row.
- **More queries in `autostorage.query`**: `stationary_points`, `calculations`, `property_values`, `steps` and `identities` build statements with optional filters, such as an identity or a level of theory (equal `exact_hash`). Geometries and models can be looked up without storing them. See the new "Queries" page of the user guide.
- `GeometryRow.get_or_create` and `ModelRow.get_or_create` return an equal row that is pending or stored, or add a new one, as `StageRow.get_or_create` does. `GeometryRow.find` only looks.
- **New examples**: a conformer search (GOAT), a saddle point optimization, a reaction path (NEB), a reaction step with its IRC, a custom identity algorithm and a custom property kind. The saddle points of the HCN/HNC examples are assigned their reaction graph.
- The examples run without ORCA, from output files in the repository, and CI tests them. They set the cores and memory of their ORCA jobs.
- **Assigned graphs** (ADR 0001): a point's graph is a `GraphAssignmentRow` (table `graph_assignment`), added to the session like any other row: `session.add(GraphAssignmentRow(stationary=stp, graph=rxn))`. It stores the protomol graph (as JSON, `types.GraphTypeDecorator`) with its `source` (`GraphSource`), the assignment it `corrects`, `is_forced`, `is_current`, its `check` result (`GraphCheck`) and `check_details`, the perceiving `protomol_version` and `autogeom_version`, and `created_at`. Only caller assignments exist so far; the other columns keep their defaults. On flush, a point's last-added caller assignment becomes current (a partial unique index allows only one), and `StationaryPointRow.graph_assignments` lists them, oldest first.
- `IdentityStationaryLink.graph_assignment_id` (and `graph_assignment`): the assignment a graph identity was computed from (`None` for the other identities, and for a minimum's graph perceived on the fly).

### Changed
- `StationaryPointRow.graph` is read-only: the current assignment's graph, or `None`. A new current assignment reruns only the point's `uses_graph` identities; a geometry or order change recomputes all of them from the current assignment.
- A graph whose symbols aren't its point geometry's, in order, raises a `ValueError` on flush, for a new assignment or the current one of a point whose geometry or order changed. A reaction graph raises only on a point of order 0 (it was any order but 1).
- `pm_low_t@0` and `pm_conn@0` return no `algorithm_cache` (the `reversed` entry is gone); their values are unchanged.
- A minimum perceived on the fly has no assignment yet, so its `graph` is `None`, and changing its order to a saddle point drops its graph identities until it is assigned a graph.

### Removed
- **`query.stationary_point_by_identity`**: use `query.stationary_points(identity=(algorithm, value))`.
- **`examples/scan.py`, `examples/stationary.py` and `examples/transition.py`**, in favor of `examples/*.qmd`, which the tests run.
- `StationaryPointRow(graph=...)`, `stp.graph = ...`, `pending_graph`, `clear_pending_graph()` and `stored_graphs()`.
- `stores_graph` on `IdentityAlgorithm`, `IdentityAlgorithmRegistry.register` and `IdentityAlgorithmRow`, and `IdentityKind.graph_preference`. Graphs stored only in `pm_low_t@0` values are not carried over; rebuild the database.

## [0.0.28] - 2026-12-09
### Changed
- Depends on `autogeom[rd]==0.0.9` (was 0.0.7) and `protomol==0.0.6` (was 0.0.5).

## [0.0.27] - 2026-12-08
### Changed
- Depends on autogeom's core release: `autogeom[rd]==0.0.7` (RDKit is an optional extra there now; autostorage needs it for the InChI and SMILES identities), and `py3dmol` directly, for `TrajectoryRow.view`. `GeometryRow` declares `symbols` and `coordinates` with autogeom's shape types (`Len(N)`, `Shape(N, 3)`, `Units("angstrom")`, replacing `CoordinatesField`), as `Geometry` does; stored values and serialization are unchanged, and a symbol/coordinate count mismatch now raises a `ShapeError` message ("Dimension 'N' ...").

## [0.0.26] - 2026-12-01
### Added
- **Transition-state identities in `pm_low_t@0`** (pm P97, P99): given a reaction graph, the value is `canonical_direction(transition_state(with_parities(low_t(rxn), geo)))`, from the reaction graph and the saddle point's own geometry, with `algorithm_cache["reversed"]`. A TS and its reverse share it; enantiomers don't. It is the TS's stored graph, so `stp.graph` of a TS is its TS graph (side slots the TS doesn't fix undetermined).
- A stationary point whose graph is a reaction graph must have `order == 1`: any other order raises a `ValueError` on flush (pm P98), for a pending graph or a stored one kept across an order change.

### Changed
- **Renamed:** `smg_low_t@1` is `pm_low_t@0` and `smg_conn@1` is `pm_conn@0` (`autostorage.pm_low_t`, `autostorage.pm_conn`; pm P93, versions `@0` while the scheme still changes). Their values are unchanged; databases are rebuilt rather than migrated.
- **The graph algorithms gate on the graph type, not the order** (pm P98): `pm_low_t@0`, `pm_conn@0` and `amchi_low_t@0` have no `orders` restriction. A species graph gives a species value at any order, so a conformational saddle point gets `pm_low_t@0` and shares its species' bin.
- Pins `protomol==0.0.5` (was `>=0.0.3`). `smg_low_t@1` (now `pm_low_t@0`) reads the parities of the sites `low_t` adds with protomol's public `with_parities` instead of the removed private helper; stored values are unchanged.

### Removed
- The interim `protomol_graph@0` (`autostorage.protomol_graph`) and `identity.SADDLE_ORDERS`: `pm_low_t@0` stores a TS's graph.

## [0.0.25] - 2026-11-30
### Added
- **Built-in `amchi_low_t@0`** (`autostorage.amchi_low_t`), kind `low_t_stereoisomer`, orders {0, 1}, `uses_graph`, not `stores_graph`: the direction-free AMChI string from amchi (`amchi.canonical_string(amchi.with_parities(amchi.low_t(gra), geo), directed=False)`), with its `atom_map`. amchi reads only the graph's `symbols`, `bonds`, `breaking`, `forming` and `charge`, so it agrees with the protomol identities on the bonds, and perceives its own stereo candidates. A TS's value ends in `/r2`, so a TS and its reverse share one value; enantiomers don't. It doesn't displace `smg_low_t@1` as a minimum's stored graph. A minimum now gets seven identities.
- **Dependency on amchi** (0.0.2 or newer, the first release with the protomol-shaped API), from the avcopan/automech channel.

### Changed
- **autogeom 0.0.6 or newer**: all-hydrogen species (H, H+, H2) get a non-empty SMILES, and so an `rdkit_smiles` identity.
- `amchi.AmchiError` (a charged graph, an ill-defined stereo parity, an unsupported element) is reported as an `IdentityGenerationWarning`, as `ValueError` is, so a failing `amchi_low_t@0` skips that identity.

## [0.0.24] - 2026-11-25
### Added
- **Model hashes**: a registry of model hash algorithms that works like the identity registry. `ModelHashAlgorithmRegistry` and the frozen dataclass `ModelHashAlgorithm` (`name`, `kind`, `hash_fn`, `programs`; no parent, since a model's hash depends on that model alone), with the built-ins `minimal@1` (`method/basis`, lower-cased) and `exact@1` (SHA-256 of the program, method, basis, and keywords). `ModelHashKind` is `minimal`, `fine`, or `exact`. When a `Database` is opened, `model_hash_algorithm` is seeded from the registry; on flush, new `ModelRow`s get a `ModelHashRow` for every algorithm that applies to their program, and edited ones are rehashed. Failing hash functions, and empty values or values of 255 or more characters, are skipped with a `ModelHashGenerationWarning`. `query.model_by_hash(algorithm, value)` selects models by hash.
- **`Model` and `Calculation`**: plain Pydantic classes (`autostorage.domain`) that `ModelRow` and `CalculationRow` inherit from, so a model can be built in memory and hashed with `ModelHashAlgorithm.hash` before it is stored.
- **Graphs for identity algorithms** (see "Changed"). autostorage depends on protomol (0.0.3 or newer). `IdentityAlgorithm.uses_graph` (and `register(..., uses_graph=True)`) marks an algorithm whose identity function reads the graph. `IdentityKind` gains `low_t_stereoisomer` (stereoisomers under the low-temperature LS scheme) and `graph` (user-registered graph schemes, off the coarse-to-fine ladder).
- **`StationaryPointRow(graph=...)`**: a protomol graph, index-aligned with the geometry, passed to the `uses_graph` algorithms on flush (the others get `None`). Without one, an order-0 point's graph is perceived once with `protomol.from_geometry` (a failure warns with `IdentityGenerationWarning` and skips the graph algorithms), and other orders skip the graph algorithms.
- **The graph is durable through the identity layer**, never a column of the point. `stp.graph` is the pending input (`StationaryPointRow(graph=...)` or `stp.graph = gra`, which marks the row dirty and is cleared by a successful flush; a failed flush keeps it), else the graph rebuilt on each read from the point's `stores_graph` link (the canonical graph relabelled by the inverse of the `atom_map`), else `None`. With several `stores_graph` links, the kind decides, following the hierarchy: `low_t_stereoisomer`, then down the ladder (`stereoisomer`, `isomer`, `formula`), then `conformer`, then `graph`, with ties by algorithm name. The hierarchy is encoded as `IDENTITY_KIND_LADDER` (exported from `autostorage.types`), `IdentityKind.rank` and `IdentityKind.graph_preference`. New: `StationaryPointRow.stored_graphs()`, `pending_graph`, `clear_pending_graph()`. A new graph on a stored point regenerates only its `uses_graph` identities; its other links are kept. On a new geometry or `order`, each `uses_graph` algorithm gets the stored graph (its own link's if it stores one, else the preferred one), read before the links are cleared and kept only if the new geometry has the same symbols in the same order; otherwise a minimum gets a perceived graph and a saddle point skips the graph algorithms. Points stored before a `stores_graph` algorithm was registered have no stored graph (no backfill). Still to come: mirror images, and a check that a given graph agrees with the geometry.
- **Built-in `smg_conn@1`** (`autostorage.smg_conn`), kind `isomer`, orders {0, 1}, `uses_graph`: the canonical JSON of `protomol.without_stereo(gra)` (a graph without stereo fields is used as it is), with the `atom_map` from `canonical_form`. Stereoisomers share it, unlike `rdkit_inchi`, and a TS gets a stereo-free identity before TS sites exist (pm P57). A reaction graph is first put in its canonical direction (`protomol.canonical_direction`, pm P58: the graph or its reverse with the smaller canonical JSON, here of the stereo-free graph), so a TS and its reverse share one value, and `algorithm_cache["reversed"]` records whether it was reversed. It is **not** `stores_graph`: the stored graph would be stereo-free, and `IdentityKind.graph_preference` ranks `isomer` above `graph`, so it would displace the stereo-aware graph (`smg_low_t@1` for a minimum, the interim `protomol_graph@0` for a TS) as the graph a point reads and regenerates its `uses_graph` identities from. Needs protomol with `canonical_direction`.
- **`IdentityResult(value, atom_map=None, cache=None)`** (a frozen dataclass, exported from `autostorage`): an identity function may return one instead of a `str`. `cache` goes into the link's `algorithm_cache`, and `atom_map` into the new nullable JSON column `IdentityStationaryLink.atom_map` (`atom_map[k]` is the geometry index of canonical atom `k`). Before a flush, a new or changed link's `atom_map` must be a permutation of its point geometry's atoms: a bad one from an algorithm warns (`IdentityGenerationWarning`) and skips that identity, and a bad one written directly raises a `ValueError` naming the point and the algorithm.
- **Built-in `protomol_graph@0`** (`autostorage.protomol_graph`), kind `graph`, any order: an `IdentityResult` whose value is `protomol.to_json` of the canonical graph and whose `atom_map` comes from `protomol.canonical_form(gra)`. It is **interim**, and now **for saddle points only** (`orders` 1 to 9, `SADDLE_ORDERS`): the durable stereo graph of a TS until TS sites exist (pm P57). A reaction graph is put in its canonical direction first (`protomol.canonical_direction`), with `algorithm_cache["reversed"]` recording it, and `StationaryPointRow.stored_graphs()` reverses it back, so `stp.graph` has the direction it was given. A saddle point gets it only when given its reaction graph; a minimum's stored graph comes from `smg_low_t@1`. New flag `IdentityAlgorithm.stores_graph` (and `register(..., stores_graph=True)`, which sets `uses_graph`; the dataclass rejects `stores_graph` without `uses_graph`): the value is the canonical graph and the `atom_map` maps it to the geometry. It is mirrored into the new column `IdentityAlgorithmRow.stores_graph`.
- **Built-in `smg_low_t@1`** (`autostorage.smg_low_t`), kind `low_t_stereoisomer`, orders {0}, `stores_graph`: the canonical graph under the low-T scheme, `protomol.to_json` of `canonical_form` of `protomol.low_t(gra)` (pm P54, P57), with the `atom_map`. A site the graph has keeps its parity, and a site the scheme adds gets its parity from the geometry (protomol's private `_with_parities_from_geometry`, pm P53), or stays undetermined where the coordinates don't decide it. It is a minimum's stored graph (kind `low_t_stereoisomer` ranks first), so a minimum's `stp.graph` is now read back from it, and an order change keeps it: a minimum turned into a saddle point gets `smg_conn@1` and `protomol_graph@0` from it. A plain `MolGraph` gives the same value as the perceived graph, and amine N invertomers get different values, though `rdkit_inchi` gives them one. A minimum now gets six identities. `smg_conn` and `smg_low_t` are exported from `autostorage`. Needs protomol 0.0.3 (`low_t`).
- New tables `model_hash_algorithm`, `model_hash` and `model_hash_link` (`ModelHashAlgorithmRow`, `ModelHashRow`, `ModelHashLink`). Only tables are added, so `create_all` upgrades an existing database. There is **no backfill**: models stored before this change, or before an algorithm was registered, get no hash links until their program, method, basis, or keywords change.

- **Stage counts**: a stage is a multiset of stationary points. `StageStationaryLink.count` (at least 1) says how many times a point occurs, so A + A is one link with count 2. `StageRow.from_points(points, is_ts=...)` builds a new stage, counting repeated points. On flush, a new or changed stage must have a point, and a TS stage exactly one, with count 1.
- **Content-addressed stages**: `StageRow.hash` is a unique, indexed `stage_hash()` (exported from `autostorage`): SHA-256 of the stage's `is_ts` and its (point ID, count) pairs, in any order. It is set on flush for new stages and for stages whose links or `is_ts` changed, so storing the same stage twice raises an `IntegrityError`, as a duplicate geometry does. `StageRow.get_or_create(session, points, is_ts=...)` returns the matching pending or stored stage, or adds a new one; writers share stages through it.
- **Balanced steps**: on flush, a new or changed step, and each step of a changed stage, must have the same element counts and total charge in both non-TS stages and its TS stage, summed over each stage's points times their counts. Spin is not checked, since steps may be spin-forbidden. An unbalanced step raises a `ValueError` naming the step and the difference.
- **Self-reaction steps**: a step's two non-TS stages may be the same stage (`chk_stage_order` is now `stage_id1 <= stage_id2`), e.g. a conformational TS whose two sides are the same stored point, as in RGD1. A self-reaction must have a TS stage: on flush, a step with `stage_id1 == stage_id2` and no `stage_id_ts` (a barrierless A → A) raises a `ValueError`.
- `StageRow.stationary_links`, `StationaryPointRow.stage_links`, and `StageStationaryLink.stage` / `.stationary`: the stage links are association objects, as identity links are. Removing a link from either list deletes it.

### Changed
- **Breaking:** the schema changes, so databases created by earlier versions must be regenerated: the new columns `stage_stationary_link.count`, `stage.hash`, `identity.value_hash`, `identity.algorithm_cache`, `identity_stationary_link.atom_map` and `identity_algorithm.stores_graph`; the rename of `identity_stationary_link.identity_cache` to `algorithm_cache`; `identity`'s unique constraint, now on `(algorithm_name, value_hash)`; and `step`'s `chk_stage_order`, now `stage_id1 <= stage_id2`.
- **Breaking:** `StageRow.stationaries` and `StationaryPointRow.stages` are read-only. Write stages through `StageRow.stationary_links`, `StageRow.from_points`, or `StageRow.get_or_create`. Empty stages, and TS stages with more than one point, now raise a `ValueError` on flush, and duplicate stages an `IntegrityError`. Unbalanced steps raise a `ValueError`.
- **Breaking:** `IdentityProtocol` is `(geo, gra=None, other_geos=None) -> str | IdentityResult`, with `gra` the protomol graph of `geo` (index-aligned) or `None`. Custom identity functions must take `gra` as their second argument, and `other_geos` must be passed by keyword or third. The built-ins ignore `gra`.
- **Breaking:** `IdentityRow.value_hash`: SHA-256 hex of `value` (`identity_value_hash()`, exported from `autostorage`), set on insert and update, as `GeometryRow.hash` is. Identities are unique by `(algorithm_name, value_hash)`, and `value` is unindexed text, so long values (canonical graphs pass Postgres's B-tree limit at INCITE sizes) can be stored. Lookups by value (`query.stationary_point_by_identity` and the flush listener) go through the hash. Databases must be regenerated.
- **Breaking:** `IdentityStationaryLink.identity_cache` is renamed `algorithm_cache` (attribute and column), and `IdentityRow` gains a nullable `algorithm_cache` (zlib-compressed JSON, like the link's). Nothing writes the identity-level cache yet; it is there so the schema doesn't change again once its use is decided. Databases must be regenerated.
- **Breaking:** `IdentityAlgorithm` and `PropertyKind` are frozen dataclasses instead of Pydantic models, as `ModelHashAlgorithm` is: their entries hold callables and are never serialized. The registries and their `register` and `get` methods are unchanged. A non-callable function now raises a `TypeError` (as does a `PropertyKind` dtype that isn't a NumPy floating type), and orders that aren't a subset of the parent's, or units that pint can't parse, a `ValueError`, instead of a pydantic `ValidationError`.
- `ModelRow.keywords` holds electronic-structure keywords only; optimizer keywords belong in `CalculationRow.input_provenance`, which is recorded but never hashed. This is documented, not enforced.

## [0.0.23] - 2026-11-19
### Added
- **`GeometryRow.hash`**: a unique, indexed SHA-256 digest of a geometry's symbols, coordinates, charge, and spin, set on insert and update by `geometry_hash()` (exported from `autostorage`). Storing an equal geometry twice raises an `IntegrityError`. **Breaking:** the new column changes the schema, so databases created by earlier versions must be regenerated.
- **`validate_stationary_order_before_flush`**: an event that sets `StationaryPointRow.is_validated` when every Hessian of the point's geometry has `order` negative eigenvalues, from autogeom's vibrational analysis (`vibrational_analysis` and `stationary_point_order`). On a mismatch, or a Hessian that is not finite, `is_validated` is reset to `False` and a new `StationaryOrderWarning` is issued. The check runs again when the point, or a Hessian of its geometry, is added, changed, or deleted. Pseudo stationary points are skipped.

### Changed
- autostorage requires autogeom 0.0.3 or newer, which added vibrational analysis, and pydantic 2.10.1 or newer, since autogeom 0.0.3 allows pydantic 2.10.0, which breaks `default_factory` fields in SQLModel table rows.
- Removed parent from `hill_formula` because it is general and applies to any
  stationary point of any order.
- Restrict orders through a set of `orders` rather than a boolean, so that
  second-order saddle-points aren't given invalid identities. Formula identities
  and duplicate identities will have `orders = None` because they apply to any
  order.

## [0.0.22] - 2026-11-15
### Added
- **`rdkit_inchi_conn`**: A built-in identity algorithm of kind `isomer`: the connectivity InChI, without stereo layers, from `autogeom.inchi(geo, stereo=False)`. Stereoisomers share one identity (e.g. cis- and trans-1,2-difluoroethene), which `rdkit_inchi` (kind `stereoisomer`) tells apart. Every new stationary point now gets four identities instead of three.
- **`IdentityStationaryLink.identity_cache`**: a dict stored as zlib-compressed JSON (`CompressedJSONTypeDecorator`), for data that makes generating identities cheaper (e.g. graph isomorphisms). Setting a top-level key in place is saved. The cache is discarded when the stationary point's geometry changes, since its identities are regenerated.
- `IdentityStationaryLink.stationary` and `IdentityStationaryLink.identity` relationships.

### Changed
- autostorage requires autogeom 0.0.2 or newer, which added the `stereo` option to `autogeom.inchi`.
- **Breaking:** `IdentityAlgorithmRow` is keyed by its `name`, like `PropertyKindRow`, instead of an integer `id`. `IdentityAlgorithmRow.parent_algorithm_id` is now `parent_algorithm_name`, and `IdentityRow.algorithm_id` is now `algorithm_name` (e.g. `IdentityRow(algorithm_name="rdkit_inchi", value=...)`). The schema changed, so databases created by earlier versions must be regenerated.
- **Breaking:** every row's `id`, and every foreign key to one, is a `uuid.UUID` assigned when the row is created, as `GeometryRow` and `PropertyValueRow` already were. Ids no longer follow creation order. Databases created by earlier versions must be regenerated.
- **Breaking:** `StationaryPointRow.identities` and `IdentityRow.stationary_points` are replaced by the link rows `StationaryPointRow.identity_links` and `IdentityRow.stationary_links`, which give access to each link's `identity_cache`. Use `[link.identity for link in stp.identity_links]` for the identities; to attach one, append `IdentityStationaryLink(identity=...)`. Removing a link from either list deletes it. The new column changes the schema, so databases created by earlier versions must be regenerated.

## [0.0.21] - 2026-11-10
### Changed
- **Breaking:** autostorage depends on [autogeom](https://github.com/avcopan/autogeom) instead of automol. autogeom is automol's `Geometry` code under a new name, which no longer clashes with the `automol` module of the older AutoMech codes. `GeometryRow` extends `autogeom.Geometry`, and its functions are imported from the package root (`autogeom.center_of_mass(geo)` instead of `automol.geom.center_of_mass(geo)`). See autogeom's [changelog](https://github.com/avcopan/autogeom/blob/main/CHANGELOG.md).
- **Breaking:** the identity framework moves from automol into autostorage (`autostorage.identity`), in a simpler form that matches `PropertyKindRegistry`:

  | before | now |
  |---|---|
  | `automol.Algorithm` | `autostorage.IdentityAlgorithm` (frozen) |
  | `automol.AlgorithmRegistry` | `autostorage.IdentityAlgorithmRegistry` |
  | `automol.IdentityKind` | `autostorage.IdentityKind` |
  | `automol.rdkit_inchi`, `rdkit_smiles`, `hill_formula` | `autostorage.rdkit_inchi`, `rdkit_smiles`, `hill_formula` |
  | `register(..., parent_algorithm=...)`, `algorithm.parent_algorithm` | `register(..., parent=...)`, `algorithm.parent` |
  | `algorithm.geometry_fn(value)` | removed; use `autogeom.from_smiles(value)` or `autogeom.from_inchi(value)` |
  | `AlgorithmAlreadyRegisteredError` on a duplicate name | `ValueError` |

  Identity functions keep the signature `(geo, other_geos=None) -> str`, but it is no longer checked at registration.
  The database schema and the algorithm names are unchanged, so existing databases keep working.

### Added
- `IdentityAlgorithmRegistry.get(name)`, which returns a registered algorithm by name.
- A user guide page on identities, including how to register a custom algorithm.

## [0.0.20] - 2026-11-09
### Changed
- **Breaking:** autostorage requires Python 3.13 or later, following [SPEC 0](https://scientific-python.org/specs/spec-0000/).
- automol is required as `>=0.0.31` (was `==0.0.27`). It brings automol's new geometry functions (e.g. `geom.select_atoms`, `geom.join`, `geom.twist`, multi-frame xyz I/O) and its fix for importing automol in conda environments without xyzrender. See automol's [changelog](https://github.com/avcopan/automol/blob/main/CHANGELOG.md).
- The conda package is published to the [`avcopan/automech`](https://prefix.dev/channels/avcopan/automech) channel on prefix.dev, which also has automol, instead of the `avcopan` channel on anaconda.org. Install it with `pixi workspace channel add https://repo.prefix.dev/avcopan/automech` and `pixi add autostorage`.
- The documentation site is built with Great Docs, with a user guide (quickstart, data models, database) whose examples are tested.
- The project follows the [copier-pixi-python](https://github.com/avcopan/copier-pixi-python) template, which also adds the README, license, and repository and documentation links to the PyPI page.

### Removed
- The out-of-date schema diagrams (`schema/`).

## [0.0.19] - 2026-10-09

## [0.0.18] - 2026-10-02

> **Breaking (no migrations):** databases created by earlier versions are not compatible —
> the `energy`/`gradient`/`hessian`/`identity_extras` tables were replaced, `property_kind` is
> keyed by name, and `identity_algorithm.deterministic` was dropped. Identity values generated
> by automol 0.0.26 may also differ from earlier ones for the same geometry (strict Hill order,
> e.g. `NH3` → `H3N`; new Lewis-structure perception for radicals and charged species).

### Added

- **`PropertyKindRow` / `PropertyValueRow`**: Generic property storage replacing `EnergyRow`, `GradientRow`, and `HessianRow`. Values are attached with `property_kind_name` (e.g. `"energy"`) or `property_kind`, validated against the kind's expected shape on flush, and stored as float64 (Hessians as float32).
- **`PropertyKind` / `PropertyKindRegistry`** (`property.py`): In-memory registry of property kinds (name, validation function, storage dtype), with default `energy_property_kind`, `gradient_property_kind`, and `hessian_property_kind`. Its entries are mirrored by name into `property_kind` when a `Database` is opened.
- **`query` module**: `query.stationary_point_by_identity(algorithm, value, include_pseudo=False)` selects stationary points by identity, accepting an `automol.Algorithm` (e.g. `automol.rdkit_inchi`), an `IdentityAlgorithmRow`, or an algorithm name.
- **`AutostorageSession`**: `sqlmodel.Session` subclass returned by `Database.session()`. All session-level listeners are bound to it rather than to every SQLAlchemy `Session` in the process.
- **`IdentityGenerationWarning`**: Issued when an identity algorithm fails for a geometry (e.g. metals, no valid Lewis structure, failed InChI) or returns an empty value; that identity is skipped instead of aborting the flush.
- **`Database` context manager** (`with Database(path) as db: ...` closes it on exit).
- **`TrajectoryRow.geometries_along(axis, at)` / `TrajectoryRow.view(axis, at)`**: Slice a (multi-dimensional) trajectory along one dimension, holding the other indices fixed at `at` (default: the lowest index of each), and animate the slice with py3Dmol.
- Top-level exports for `PropertyKindRow`, `PropertyValueRow`, `PropertyKind`, `AutostorageSession`, and `IdentityGenerationWarning`.

### Changed

- **Bump** `automol` to v0.0.26.
- **`GeometryRow`** now gets automol 0.0.26's validation: symbols are checked and canonicalized (`"cl"` → `"Cl"`), spin must be consistent with the electron count, and `pint.Quantity` coordinates are converted to Angstrom (via automol's `CoordinatesField`).
- **`GeometryRow.relabel_atoms()`** returns a new, unsaved row with a fresh `id`, so the result can be persisted.
- **Every identity now lives in `IdentityRow`**: `add_registry_identities_before_flush` attaches identities for all registered algorithms to `StationaryPointRow.identities` via `IdentityStationaryLink`, instead of routing some to a child `IdentityExtraRow`. Identities are also regenerated when a stationary point's geometry is reassigned, and stationary points added in the same flush share sibling identities (e.g. SMILES).
- **`IdentityAlgorithmRow.name`** is unique, and `create_identity_algorithms()` updates the `kind`/parent of existing rows to match the registry.
- **`Database.session()`** returns a `sqlmodel.Session` (`AutostorageSession`), so `session.exec(...)` is available. The engine URL is built with `sqlalchemy.URL.create`, so paths containing `?` or `#` work.
- **Trajectory ndim check** is now a session-level `before_flush` listener (`verify_trajectory_geometry_ndim`), so an inferred `TrajectoryRow.ndim` is persisted.
- Decompression of stored arrays is capped at `types.MAX_DECOMPRESSED_BYTES`, and truncated compressed streams are rejected with a `ValueError`.
- **Dict JSON columns** (`ModelRow.keywords`, `CalculationRow.input_provenance`/`output_provenance`, `ValidationRow.extras`) now use `MutableDict`, so in-place edits (e.g. `calc.input_provenance["x"] = 1`) are persisted on commit.
- **`Database.__init__`** disposes its engine if schema creation or registry seeding fails. The `PRAGMA foreign_keys=ON` hook is a module-level listener, and the no-op `from .models import *` was removed.
- **Schema**: dropped the redundant `ix_step_stage_id1` index (`stage_id1` is the leading column of the `step` unique indexes).
- Internal cleanup: all cascading foreign keys are declared with `models._fk_field()` (moved from `types.py`), and the `events` listeners use typed helpers instead of `Any`.

### Fixed

- Opening an existing database from a new process no longer inserts duplicate `property_kind` rows.
- Property kinds loaded from the database (rather than the in-process registry objects) no longer fail validation with a `TypeError`.
- Energies and gradients are stored at float64 precision again (were float32); integer energies and `(N, 3)` gradients are accepted.
- `verify_valid_stationary_has_hessian` is enforced again (it was disabled and referenced the removed `GeometryRow.hessians`).
- `tests/scratch*.py` files are no longer imported by `pytest --doctest-modules`.

### Removed

- **`IdentityExtraRow`**: Non-deterministic identifiers (e.g. SMILES, Hill formula) are no longer stored in a separate `identity_extras` table.
- **`EnergyRow`, `GradientRow`, `HessianRow`**: Replaced by `PropertyValueRow`.
- **`IdentityAlgorithmRow.deterministic`**: Removed along with `automol.Algorithm.deterministic` in automol 0.0.26.
- Unused `algorithm_cache` columns on `IdentityRow` and `IdentityStationaryLink`.
- `stereomolgraph` and `irmsd` dev dependencies (no longer used by automol).
- **`types.CompressedJSONTypeDecorator`**: Unused by any model.

## [0.0.17] - 2026-09-19

### Added

- **`IdentityAlgorithmRow`**: New table storing chemical identifier algorithms from `automol.ident.AlgorithmRegistry`, with fields for `name`, `kind` (`IdentityKind`), `deterministic` flag, and optional `parent_algorithm_id` for algorithms that depend on a parent (e.g., conformer identities derived from InChI). Each algorithm row links to its `IdentityRow` and `IdentityExtraRow` instances.
- **`create_identity_algorithms()`**: Populates all identity algorithms from `automol.ident.AlgorithmRegistry` into the database, building the parent→child hierarchy recursively.
- **Top-level exports**: Added `IdentityAlgorithmRow`, `IdentityStationaryLink`, `StageStationaryLink`, and `StepValidationLink` to `autostorage.__all__`.

### Changed

- **`IdentityRow`**: Now references `IdentityAlgorithmRow` via `algorithm_id` foreign key instead of storing `kind`/`algorithm` as direct columns. The unique constraint changed from `(kind, algorithm, value)` to `(algorithm_id, value)`. Relationships to `IdentityAlgorithmRow` added via `algorithm` field.
- **`IdentityExtraRow`**: Now references `IdentityAlgorithmRow` via `algorithm_id` foreign key; the `attribute` column was removed in favor of the algorithm relationship.
- **Identity event listeners** (`events.py`): Complete refactor to work with `IdentityAlgorithmRow`-based approach:
  - `_find_or_create_identity()` replaced with `_get_or_create_identity()` that uses `(algorithm_id, value)` keys and maintains a per-flush cache (`_IdentityCache`, `_IdentityExtraCache`) to avoid duplicate lookups.
  - New `_IdentityFlushContext` dataclass manages per-flush state (session, caches).
  - `_resolve_parent_identity()` resolves parent identities and sibling geometries for non-deterministic algorithms.
  - `_attach_algorithm_identity()` creates and attaches identities based on whether the algorithm is deterministic or requires a parent.
  - Sibling geometry resolution now queries via `IdentityStationaryLink` joins instead of walking in-memory relationships.

## [0.0.16] - 2026-09-11

### Changed

- **`GeometryRow.id`**: Changed from an auto-incrementing `int` to a `uuid.UUID` (`default_factory=uuid.uuid4`). All dependent `geometry_id` foreign keys (`CalculationGeometryLink`, `GeometryTrajectoryLink`, `EnergyRow`, `GradientRow`, `HessianRow`, `StationaryPointRow`) updated from `int | None` to `uuid.UUID | None` accordingly.
- **`_find_or_create_identity`**: Compares and stores `identity.algorithm` directly instead of `str(identity.algorithm)`.
- **Bump** `automol` to v0.0.24.

### Fixed

- **Identity auto-population event listener** (`add_registry_identities_before_flush`, renamed from `add_inchi_identities_before_flush`): Now generates an identity for every algorithm in `automol.ident.AlgorithmRegistry` (previously only InChI), excluding SMILES and Hill formula, which continue to be attached separately as `IdentityExtraRow`s. Non-InChI algorithms are passed the InChI identity's sibling geometries (`other_geos`); when an algorithm's value matches a sibling's geometry, that sibling's existing identity row is reused instead of creating a duplicate.

## [0.0.15] - 2026-09-02

### Fixed

- **Identity auto-population event listeners** (`add_inchi_identities_before_flush`, `add_smiles_extras_before_flush`, `add_hill_extras_before_flush`): Now correctly handle `StationaryPointRow` objects created with relationship objects (`geometry=geo_row`) in addition to foreign key IDs (`geometry_id=geom.id`). Previously, the listeners only checked `geometry_id` and used `session.get()` to load the geometry, which failed when objects were created with relationships and added together without intermediate flushes (as in batch workflow patterns). The fix tries the relationship first, then falls back to FK-based loading, supporting both creation patterns.

## [0.0.14] - 2026-09-01
### Changed
-- **Bump** `automol` to v0.0.23 to resolve dependency installations

## [0.0.13] - 2026-08-31
### Added

- **`.claude/CLAUDE.md`**: Project-level guidance for Claude Code, documenting module architecture, layering rules, Pixi task commands, and autostorage-specific conventions.
- **`docs/source/models.md`**: Dedicated documentation page for the row models and their relationships.
- **Schema diagrams** (`schema/`): Added Pintora source files and rendered SVG/PNG diagrams for both simplified and full database schemas.
- **`examples/stationary.py`**: Example demonstrating stationary points, stages, and steps with H2O geometries.
- **`examples/scan.py`**: Example showing PES scan workflow with trajectory data.
- **`examples/transition.py`**: Example illustrating transition state and reaction pathway modeling.
- **`tests/test_events.py`**: Comprehensive test suite for SQLAlchemy ORM event listeners.
- **Top-level exports**: Added `CalculationTrajectoryLink`, `GeometryTrajectoryLink`, and `events` module to `autostorage.__all__`.

### Changed

- **Module consolidation**: Collapsed `src/autostorage/models/` directory (with separate `calc.py`, `data.py`, `geom.py`, `link.py`, `rxn.py`, `traj.py` files) into a single `src/autostorage/models.py` file — all row models, link tables, and helpers now live in one module, eliminating circular import complexity while maintaining logical organization via internal sections (link tables, existential data, stationary points, reaction network, identities).
- **Documentation reorganization**: Streamlined Sphinx docs — consolidated data model, development, and events pages into focused `models.md` and updated `database.md`; refreshed `index.md` and `quickstart.md` to reflect current architecture.
- **Examples refactor**: Replaced single `stationary_point.py` example with three focused examples (`stationary.py`, `scan.py`, `transition.py`), each demonstrating a distinct workflow pattern.
- **Test simplification**: Removed `tests/conftest.py` and test data files (`tests/data/*.xyz`, `*.gz`) — tests now use inline synthetic data instead of external fixtures.

### Removed

- **Alembic migrations** (`migrations/`, `alembic.ini`, `tests/test_migrations.py`, `pixi run migrate`): Removed for now; `alembic` remains a dev dependency for when migrations are reintroduced. Schema for fresh/in-memory `Database` instances is unaffected, still built via `create_all()`.
- **`src/autostorage/exc.py`**: Custom exception classes (`DataIntegrityError`, `ResultShapeError`) removed — validation errors now use standard Python exceptions or SQLAlchemy's built-in constraint violations.
- **`CalcType` and `CalcStatus` enums**: Removed from `types.py` and top-level exports — calculation type/status classification deferred to workflow layer or removed entirely.
- **Documentation files**: Deleted `docs/source/data-model.md`, `docs/source/development.md`, and `docs/source/events.md` (content consolidated into `models.md` and other updated docs).
- **`examples/stationary_point.py`**: Superseded by the three new focused examples.

## [0.0.12] - 2026-07-23
### Added

- **`GeometryRow.geometry_hash`, `.find_or_create`**: A `sha256` hash of `symbols`/`coordinates`/`charge`/`spin`, backed by a unique constraint, plus a `find_or_create` classmethod (same `commit`-flag pattern as `ModelRow.find_or_create`) that reuses a matching row instead of inserting a duplicate. Only catches bit-identical content — a rotated/translated/jittered near-duplicate conformer still gets its own row.
- **Migration** for the new `geometry.geometry_hash` column: backfills existing rows before tightening to `NOT NULL` + unique, since SQLite can't add a populated column straight to that state.

### Changed

- **`Database.merge_from`**: `GeometryRow` is now deduplicated against the target's existing content (via `GeometryRow.find_or_create`), alongside `ModelRow` and non-auto-managed `IdentityRow`s.

### Fixed

- **Stationary/Hessian order-consensus revalidation**: Moved from per-instance `before_insert`/`before_update` mapper events (`validate_geometry_orders`) to a session-level `before_flush` listener (`revalidate_geometry_orders_on_insert_update`). The mapper event fired too late in the flush cycle to persist mutations to already-clean sibling `StationaryPointRow`s, so SQLAlchemy silently dropped those updates instead of writing them.
- **`_recompute_geometry_stationary_validity`**: Skips a `HessianRow` whose `.order` can't be computed yet (still pending its own shape validation later in the same flush) instead of raising the raw `ValueError`.

## [0.0.11] - 2026-07-23
### Added

- **`ModelRow.find_or_create`, `IdentityRow.find_or_create`**: Look up a matching row by content before creating one, with a `commit` flag (default `True`; pass `False` to only flush, leaving the caller's transaction open for staging several dedup lookups that must succeed or fail together). `unique_model`/`unique_identity` don't catch duplicates when a nullable column (`program_version`, `basis`) is `NULL`, since SQL treats `NULL` as distinct from itself in unique constraints — callers constructing and saving a fresh row each time (without every field set) were silently accumulating duplicate rows for the same logical model/identity, which broke downstream lookups keyed on `model_id`/`identity_id`.
- **`StageRow.find_or_create`, `StepRow.find_or_create`**: Same pattern as `ModelRow.find_or_create`, for stages and steps.
- **`BaseLink.create(*rows, **attrs)`**: Construct a link row by matching each positional row to its relationship by type (e.g. `CalculationGeometryLink.create(calc, geo, role=Role.INPUT)`), replacing the removed per-row `*_link()` wrapper methods below. Raises if a row's type matches more than one unfilled relationship (e.g. a link table with two relationships to the same row model), rather than silently picking one by declaration order.
- **`Database.merge_from(source_db, *, commit=True)`** (`autostorage.merge`, new module — `merge_databases()`, `MergeReport`): Copy another database's contents into this one, remapping ids/foreign keys and deduplicating content-unique rows (`ModelRow`, non-auto-managed `IdentityRow`s) against this database's existing data. InChI/conformer identities are deliberately left for `add_inchi_identities`/`assign_conformer_ids` (see `events.py`) to regenerate on insert, so matching conformers collapse onto one shared identity across the merged databases. Nothing commits until every table copies without error. Returns a `MergeReport` of rows copied/reused per table.
- **`GeometryRow.symmetry_number`**: Cached property (`functools.cached_property`) computing the molecular symmetry number from stereo-preserving graph automorphisms, via `stereomolgraph`. Safe to cache indefinitely since `symbols`/`coordinates` are immutable after insert (`verify_geometry_immutable_fields`).
- **`autostorage.utils.export_mess_input()`**: Render a sequence of `StepRow`s as MESS `Well`/`Bimolecular`/`Barrier` input blocks, with energies (electronic + harmonic ZPE, relative to a reference stationary point) and symmetry numbers (`GeometryRow.symmetry_number`) resolved from the database. A barrierless step's TS block has no geometry to compute a symmetry number from and gets a flagged `TODO(autostorage)` placeholder instead. Does not emit `Model`/`EnergyRelaxation`/`CollisionFrequency` blocks; the caller must prepend those.
- **`autostorage.utils.plot_pes()`, `PESPlot`**: Render the same step sequence as a potential energy surface diagram (a Matplotlib figure of level/connector segments along an unlabeled ordinal x-axis), with `PESPlot.save()` and Jupyter rich display (`_repr_png_`) support. A species/TS with no `EnergyRow` at the given model is drawn flagged (dashed, muted gray) rather than omitted.
- **`examples/stationary_point.py`**: Runnable end-to-end example building a synthetic water optimization + frequency workflow, touching every row model except `StageRow`/`StepRow` and their reaction-specific link tables.
- **`TimestampMixin`**: Adds server-managed `created_at`/`updated_at` columns to every `BaseRow` subclass.
- **`CalcStatus`**: Lifecycle status enum (`PENDING`/`RUNNING`/`SUCCEEDED`/`FAILED`) for a new `CalculationRow.status` column (default `PENDING`), paired with a new `CalculationRow.error_message` column.
- **`CompressedArrayTypeDecorator`**: Stores NumPy arrays as zlib-compressed `.npy` binary data, preserving shape and dtype for arrays of any dimensionality. Replaces `FloatArrayTypeDecorator`/`Float32BytesTypeDecorator` on `GeometryRow.coordinates`, `GradientRow.value`, and `HessianRow.value` — the latter previously stored a flattened, shapeless raw float32 buffer.
- **`StationaryPointRow.identity(kind=..., algorithm=...)`**: Return the first already-loaded identity matching kind and/or algorithm.
- **`CalculationRow.input_geometries`, `.output_geometries`, `.input_trajectories`, `.output_trajectories`**: Properties filtering linked geometries/trajectories by `Role`.
- **`Database.add_all()`**: Bulk counterpart to `add()`.
- **`Database.get_or_none()`**: Like `get()`, but returns `None` on a miss instead of raising.
- **`Database.exists()`**: Check whether any row matches a statement via a single `EXISTS` subquery, without materializing a match.
- **`Database.__enter__`/`__exit__`**: Support `with Database(...) as db:`; rolls back the session on an exception before closing.
- **`IdentityRow.unique_identity`**: Unique constraint on `(kind, algorithm, value)`.
- **Reverse-lookup and FK indexes**: Added to the trailing column of every composite-PK link table, to `ModelRow`/`StepRow` (null-safe unique indexes, since their existing unique constraints don't catch duplicates where a nullable column differs only by `NULL`), and to previously-unindexed foreign keys (`CalculationRow.model_id`, and `geometry_id`/`calculation_id` on `EnergyRow`, `GradientRow`, `HessianRow`, `StationaryPointRow`, `ValidationRow`).
- **Event listeners**: `verify_geometry_immutable_fields` (rejects changes to `GeometryRow.symbols`/`.coordinates` after insert), `verify_stage_ts_consistency` (validates a `StepRow`'s stages agree with it on transition-state status), `revalidate_geometry_orders_on_hessian_delete` (keeps `StationaryPointRow.is_valid` correct when the Hessian establishing order consensus is deleted).
- **Alembic migrations** (`migrations/`, `alembic.ini`, `pixi run migrate`): Evolve an existing on-disk database's schema in place, targeted via `AUTOSTORAGE_DATABASE_URL`; fresh/in-memory `Database` instances (including tests) are unaffected, still built via `create_all()`.

### Changed

- **`Database` engine**: JSON columns now serialize with sorted keys, so equality filters on JSON columns (e.g. `CalculationRow.input_provenance == prov`) match regardless of the dict's key insertion order.
- **`Database.exec_all()`**: Now returns a `list` instead of a lazy iterator.
- **`Database.flush()`**: Also expires all session objects, so an already-loaded object whose row was removed by a DB-level `ondelete="CASCADE"` during the flush reloads (or raises) on next access instead of reading back stale.
- **`Role` enum columns** (`CalculationGeometryLink.role`, `CalculationTrajectoryLink.role`): Store the enum's `.value` instead of its member name.
- **`ValidationRow.calculation_id`**: Now `NOT NULL` and indexed.
- **`HessianRow.harmonic_frequencies`**: Now a `functools.cached_property` instead of a plain `property`, since vibrational analysis re-diagonalizes the Hessian on every call and `.order` (used to recompute `StationaryPointRow.is_valid` for every sibling Hessian of a geometry, on every relevant flush) depends on it. Invalidated automatically on `.value` update by the new `invalidate_hessian_frequency_cache` event listener.
- **`matplotlib`, `stereomolgraph`**: Now required (not optional/dev-only) dependencies, for `plot_pes()`/`export_mess_input()` and `GeometryRow.symmetry_number` respectively.

### Fixed

- **`Database`**: `PRAGMA foreign_mode=DELETE` (not a valid SQLite pragma) corrected to `PRAGMA journal_mode=DELETE`, the intended WAL-mode fallback.
- **`GradientRow`/`HessianRow` shape validation, `StationaryPointRow`/`HessianRow` order validation, `StepRow` stage-consistency validation, `add_inchi_identities`, `assign_conformer_ids`**: Now resolve the target's geometry/relationship via the session when only the FK id was set (not the relationship itself), so validation and automatic identity attachment are no longer silently skipped in that case.
- **`ValidationRow`**: Removed a duplicate explicit `id` field that shadowed the one already provided by `BaseRow`.

### Removed

- **`BaseRow.save()` and `BaseLink.save()`**: Duplicated `Database.add()`/`Database.merge()` with a non-obvious "always commits" side effect. Use `db.add(row)` / `db.merge(row)` directly.
- **`GeometryRow.calculation_link()`, `.trajectory_link()`, `.stationary_point()`, `.energy()`, `.gradient()`, `.hessian()`**: Unused one-line wrappers around link/result-row constructors. Construct the row directly instead (e.g. `HessianRow(calculation=..., geometry=..., value=...)`).
- **`TrajectoryRow.geometry_link()`, `.calculation_link()`**: Unused one-line wrappers; construct the link row directly.
- **`CalculationRow.geometry_link()`, `.trajectory_link()`**: Unused one-line wrappers; construct the link row directly.

## [0.0.10] - 2026-07-17
### Added

- **`events.py`**: House custom `sqlalchemy` events.
  - **`assign_conformer_ids`**: Auto-tag duplicate conformers sharing an InChI with a shared `conformer`-kind `IdentityRow`.
- **`exc.py`**: Custom `Exception` classes.
- **`types.py`**: Custom typing.
  - **`CalcType`**: Normalize `CalculationRow.calc_type`.
- **`Database(wal=...)`**: Enable SQLite WAL journal mode.
- **`irmsd` dependency**: Conformer RMSD comparisons.

### Changed

- **Module refactor**:
  - `models/` -> `models.py` to consolidate logic and address circular import concerns.
- **`BaseRow`**: Provide a `.save()` method for standard auto-incremented ID tables.
- **`BaseHashedRow`**: Provide a `.resolve()` method for hashed tables, searching the database for matching hashes.
- **`BaseResultRow`**: Provide a `.query()` method for result tables (`EnergyRow`, `GradientRow`, `HessianRow`), searching the database for existing results.
- **`BaseLink`**: Provide a `.save()` method for non-incremented ID tables (e.g., links).
- **Table models**: Adjust fields and relationships on several models.
- **Dependency version**:
  - **`automol`**: Bump to `0.0.19`.
  - **`ty`**: Bump to `>=0.0.59,<0.0.60`.
- **`autostorage` layering**: Updated to `utils -> database -> events -> models -> types | exc`.
- **Supported platforms**: Restrict to `linux-64`; pin `python` to `>=3.12,<3.14`.

### Fixed

- **`tests`**: Reflect changes.

### Removed

- **`calculate` module** in favor of direct calls to `automol`.
- **`query.py` and `select.py`** in favor of class methods on table models.
- **`PartialMixIn`** due to type safety concerns.
- **`ComparisonMixIn`**.
- **`automatics` dependency** (discontinued package).
- **`qcdata` dependency** (no longer used).
- **`examples` directory**.

## [0.0.9] - 2026-06-18
### Added
- `calculate` module for calculating properties of database rows.
- `GradientRow` and `HessianRow` for storing respective values.
- Event listeners for validating shape of gradient and Hessian values.
- `ValidationRow` for assocating validation calculations (such as `Intrinsic Reaction Coordinate`) with elementary steps.
- `ModelRow.hash` (from `automatics`) as a unique constraint.
- `query` module combining `select` statements and `db.exec` methods for convenience.
- `xyzrender` as a dev / optional dependency.

### Changed
- Bump `automatics` to v0.0.6,
- Bump `automol` to v0.0.16.

### Fixed
- Tests to reflect changes.

### Removed
- `read` module in favor of class methods.

## [0.0.8] - 2026-06-12
### Added

- **`BaseRow` model**: Manage universal attributes and mixin methods across all row models.
- **`ComparisonMixin`**: Define equivalency behavior between database rows without including row IDs.
- **`IdentityExtraRow`**: Tag identities with non-queryable attributes (e.g., SMILES strings).
- **`select` module**: Convenience methods for generating `SelectOfScalar` objects.
- **`database.get()`**: Retrieve a row from the database by ID.
- **`database.exec` methods**: Return first, all, or one match to a `SelectOfScalar` query.
- **`read` module**: Read common file types (e.g., '.xyz') into database instances.
- **`automatics` dependency**: Maintain a single source of truth for core `autosuite` objects.
- **`ModelRow`**: Store pertinent information about a calculation model.
- **`TrajectoryRow`, `StageRow`, `StepRow`**: Define input/output relationships between `GeometryRow`, `StationaryPointRow`, and `CalculationRow`.

### Changed

- **Module refactor**: 
  - `Calculation` and related modules exported to `automatics` as `Model`.
- **CalculationRow**: Store provenance and IDs of input/output `GeometryRow` and `TrajectoryRow` entries.
- **Dependency version**:
  - **`automol`**: Bump to `0.0.14`.
- **`autostorage` layering**.
- **Model organization**:
  - **`geom` module**: Models related to molecular geometries.
  - **`calculation`**: Models related to calculation inputs and outputs.

### Removed

- **`db.find()` and `db.find_or_add()`**.


### Fixed

- **`Database.session()`**: Yield a persistent session.
- References to `AutoStore`.


## [0.0.7] - 2026-04-30
- Renames library to "AutoStorage" to avoid PyPI name conflicts
- Exposed lower-level types and utilities to the top-level import

## [0.0.6] - 2026-04-27
- Explicitly set the Pixi Ty version to match the current marketplace extension.

- Added database convenience methods:
  - row_to_dict() for serializing rows to dictionaries (optionally including default fields)
  - verify_single_iteration() to ensure Database.find() returns exactly one RowModel

- Updated Database behavior:
  - All methods (except delete()) now return full SQLModel objects instead of RowIDs
  - Added eager_load parameter to add() and find() to include relationships on returned objects
  - Introduced find_or_add() as a convenience wrapper (find() → add() if no match)
  - Replaced query() entirely with find(), which accepts partially or fully populated models

- Introduced partial model support:
  - RowModel.partial(**attrs) allows constructing models with missing required fields for querying
  - Implemented via autostore.models.optional using a PartialMixin

- Refactored model structure:
  - Split autostore/models.py into autostore/models/* for improved organization
  - Separated provenance data into a new ProvenanceRow
  - Shortened some lengthy model attribute names.
  - Standardized model attributes to snake_case

- Refined domain models and logic:
  - CalculationRow.calc_type changed from str → str | None to reduce redundancy (handled at lower levels)
  - Updated calcn.core.project to avoid mutating original Calculation instances
  - Updated calcn.core.hash_full to reflect CalculationRow refactor

- Simplified module structure:
  - Removed standalone autostore/qc
  - Moved relevant functionality onto row models (CalculationRow, ProvenanceRow, GeometryRow)

- StationaryPointRow now cascade-deletes when linked GeometryRow or CalculationRow is deleted

- Reworked test suite to improve modular testing and debugging

## [0.0.5] - 2026-04-09
### Added
- Added superprogram fields to CalculationRow.
- Updated qc interfaces to reflect update from qcio -> qcdata
- Database row models moved from models/* to models.py
- Added Database methods for adding, getting, and querying rows from database
- CalculationGeometryLink table to associate Calculation with input/output Geometries
  - Calculation Geometries can be accessed by CalculationRow.geometries
  - Geometry Calculations can be accessed by GeometryRow.calculations
- Placeholder MetricRow for storing identifying properties




## [0.0.4] - 2026-04-01

## [0.0.3] - 2026-01-29
### Added
- Geometry hash field populated by event listener
- Calculation object with hash registry
- Calculation hash table populated by event listener
- Interconversion of Calculation and QCIO ProgramInput objects
- Read energy from database

### Fixed
- Specify Calculation-Energy and Geometry-Energy as many-to-one relationships
- Uniqueness constraint in CalculationHashRow

## [0.0.2] - 2026-01-28
### Added
- `qc` submodule for interconversion with `QCIO` objects

### Fixed
- Fix coordinate units (Angstrom) in geometry table

## [0.0.1] - 2026-01-28
### Added
- Write energy to database
