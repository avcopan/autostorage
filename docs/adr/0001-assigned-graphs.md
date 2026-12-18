# Assigned graphs: stored graph claims, separate from identity

A geometry can't tell an identity algorithm everything: a saddle point's connectivity, its
breaking and forming bonds and changing stereo features, and the charges and spins of a
complex's fragments. So each stationary point has **assigned graphs**: protomol graphs,
index-aligned with its geometry, given by a caller, perceived from the geometry, or added as a
graph correction. Each is stored as its own row (`GraphAssignmentRow`, added to the session
like any other row, not through a `StationaryPointRow` keyword) with its source, a forced
flag, the verdict of its check against the geometry, and a timestamp. An assignment's claim
(graph, source, forced flag) is a record of what was claimed, which can be wrong, and is
never edited. Its verdict (`check`, `check_details`) describes the point's current geometry:
it is recomputed for the point's current assignment when the point's geometry or order
changes, with no history kept. A graph correction is a new assignment, never an edit: a
parity measured at the graph's own stereo sites, or connectivity perceived on a minimum. A
rule decides which assignment is current: a graph correction supersedes, a forced assignment
is never superseded, and a new caller assignment always becomes current (timestamps are a
record only, never the ranking). A forced assignment gains a non-current graph correction
for each geometry change it disagrees with; earlier ones stay as records of geometries the
point no longer has. Identity algorithms read the current assignment, and each identity
link records which one it read. Identity values are direction-free names that are never read
back as graphs.

Terms: **Assigned graph**, **Reactive saddle point** and **Conformational saddle point** in
the Home Repo glossary (`git@github.com:avcopan/home.git`, `GLOSSARY.md`). A point's category
is the type of its current assigned graph, so it is not stored.

## Considered options

- **The graph stored only as an identity value** (autostorage 0.0.28, `stores_graph`):
  identity and storage were coupled, reading the graph back needed a `reversed` flag and an
  inverse atom map, and replacing the algorithm with a new version put the graph at risk.
- **One mutable graph per point**: it loses what the caller asked for, and so the record that
  a search landed somewhere else.
- **Rebuilding the graph from the reaction network**: steps have no atom map, their sides are
  unordered, and a step can be added after its saddle point.
- **Recording mismatches as `ValidationRow`s**: those belong to calculations and steps, not
  points. The check result lives on the assignment instead.
- **A global "keep the caller's graph" mode**: too coarse. The override belongs to the one
  assignment the caller knows better (the forced flag).
- **A verdict tied to one geometry**, by recording the geometry on each assignment, or by a
  separate table of check results keyed by (assignment, geometry): it keeps every verdict, but
  nothing needs the old ones yet. The separate table is the upgrade path if verdict history is
  ever needed.
