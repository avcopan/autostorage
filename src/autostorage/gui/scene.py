"""3D views of a stage's points, as HTML."""

from collections.abc import Collection, Mapping

import py3Dmol
from autogeom import Geometry
from autogeom.view import view as geometry_view

VIEW_HEIGHT = 220
"""Height of a stage's views, in pixels."""


def geometry_html(
    geo: Geometry,
    marked: Mapping[str, Collection[tuple[int, int]]] | None = None,
    bonds: Collection[tuple[int, int]] = (),
    *,
    label: bool = False,
    background: str = "white",
) -> str:
    """Return a 3D view of a geometry that fills its iframe.

    Args:
        geo: Geometry.
        marked: Bonds to draw dashed, by color.
        bonds: With `marked`, every bond of the geometry's graph. The others are drawn
            solid; without `marked`, the viewer finds the bonds by distance.
        label: If `True`, label atoms by index.
        background: Color behind the geometry.
    """
    view = py3Dmol.view(width="100%", height="100vh")
    view.setBackgroundColor(background)
    marked = {color: group for color, group in (marked or {}).items() if group}
    if marked:
        dashed = {bond for group in marked.values() for bond in group}
        # Given the bonds, the viewer doesn't draw its own over the dashed ones
        view.addModel(_mol_block(geo, [b for b in bonds if b not in dashed]), "sdf")
        view.setStyle({}, {"stick": {}, "sphere": {"scale": 0.3}})
    else:
        geometry_view(geo, view=view)
    for color, group in marked.items():
        for i, j in group:
            start, end = (
                dict(zip("xyz", geo.coordinates[k].tolist(), strict=True))
                for k in (i, j)
            )
            view.addCylinder(
                {
                    "start": start,
                    "end": end,
                    "radius": 0.1,
                    "color": color,
                    "dashed": True,
                }
            )
    if label:
        for i in range(geo.atom_count):
            view.addLabel(
                str(i),
                {
                    "backgroundOpacity": 0.0,
                    "fontColor": "black",
                    "alignment": "center",
                    "inFront": True,
                },
                {"index": i},
            )
    # The zoom fits the height only, which crops the sides of a narrow view
    view.zoomTo()
    view.startjs += "viewer_UNIQUEID.zoom(Math.min(1, innerWidth / innerHeight));\n"
    style = f"<style>body {{ margin: 0; background: {background}; }}</style>"
    return style + view._make_html()  # noqa: SLF001


def _mol_block(geo: Geometry, bonds: Collection[tuple[int, int]]) -> str:
    """Return a V2000 MOL block with the given bonds, all drawn as single."""
    lines = [
        "",
        "",
        "",
        f"{geo.atom_count:3d}{len(bonds):3d}  0  0  0  0  0  0  0  0  0 V2000",
    ]
    for symbol, (x, y, z) in zip(geo.symbols, geo.coordinates.tolist(), strict=True):
        lines.append(f"{x:10.4f}{y:10.4f}{z:10.4f} {symbol:<3} 0  0")
    lines += [f"{i + 1:3d}{j + 1:3d}  1  0" for i, j in bonds]
    return "\n".join([*lines, "M  END", ""])
