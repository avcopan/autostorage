"""Static 3D pictures of geometries, as SVG: shaded balls and sticks.

Browsers draw only about 16 live 3D views at once, too few for a page of results.
"""

from collections.abc import Collection

import autogeom
import numpy as np
from autogeom import Geometry, element

COLORS = {
    "H": "#f2f2f2",
    "B": "#f0a58f",
    "C": "#7d858c",
    "N": "#3f63e0",
    "O": "#e2352b",
    "F": "#6fcf4a",
    "Si": "#d9b98c",
    "P": "#f08a24",
    "S": "#e8c526",
    "Cl": "#2fbf3a",
    "Br": "#9c3a2a",
    "I": "#8a2fa8",
}
OTHER_COLOR = "#c77fb5"
OUTLINE = "#4a5056"  # visible on light and dark backgrounds
BALL_SCALE = 0.42  # of the covalent radius
STICK_WIDTH = 0.2  # Angstrom
MARGIN = 0.25  # Angstrom
MIN_EXTENT = 2.4  # Angstrom, so that a lone atom doesn't fill the picture
TILT = np.radians([14, 10])  # off the flat view, so atoms rarely hide one another

Bond = tuple[int, int]


def geometry_svg(
    geo: Geometry,
    bonds: Collection[Bond] | None = None,
    dashed: Collection[Bond] = (),
) -> str:
    """Return a picture of a geometry, seen from its broadest side.

    Args:
        geo: Geometry.
        bonds: Bonds to draw. If `None`, they are found by distance.
        dashed: The ones among them to draw dashed, such as breaking bonds.
    """
    if bonds is None:
        rows, columns = np.nonzero(np.triu(autogeom.adjacency_matrix(geo)))
        bonds = list(zip(rows.tolist(), columns.tolist(), strict=True))
    xyz = broadside(np.asarray(geo.coordinates, dtype=float))
    xyz[:, 1] *= -1  # SVG's y axis points down
    radii = [BALL_SCALE * element.covalent_radius(s) + 0.05 for s in geo.symbols]
    colors = [COLORS.get(symbol, OTHER_COLOR) for symbol in geo.symbols]

    # Painted from back to front
    shapes = [
        (xyz[i, 2], _ball(xyz[i], radii[i], symbol))
        for i, symbol in enumerate(geo.symbols)
    ]
    unordered = {frozenset(bond) for bond in dashed}
    for i, j in bonds:
        middle = (xyz[i] + xyz[j]) / 2
        half = np.linalg.norm(middle - xyz[i])
        is_dashed = frozenset((i, j)) in unordered
        for k in (i, j):
            # From the ball's surface: a bond toward the viewer crosses in front of it
            reach = min(0.9 * radii[k] / half, 1) if half else 0
            start = xyz[k] + reach * (middle - xyz[k])
            depth = (start[2] + middle[2]) / 2
            shapes.append(
                (depth, _stick(start, middle, colors[k], is_dashed=is_dashed))
            )
    shapes.sort(key=lambda shape: shape[0])

    pad = np.array([max(radii) + MARGIN] * 2)
    low, high = xyz[:, :2].min(axis=0) - pad, xyz[:, :2].max(axis=0) + pad
    grow = np.maximum(MIN_EXTENT - (high - low), 0) / 2
    low, high = low - grow, high + grow
    x, y, width, height = (*low, *(high - low))
    gradients = "".join(_gradient(symbol) for symbol in dict.fromkeys(geo.symbols))
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="400" height="300" '
        f'viewBox="{x:.3f} {y:.3f} {width:.3f} {height:.3f}">'
        f"<defs>{gradients}</defs>{''.join(svg for _, svg in shapes)}</svg>"
    )


def broadside(xyz: np.ndarray) -> np.ndarray:
    """Return centered coordinates turned so that z, toward the viewer, is thinnest.

    It is a rotation, never a reflection, so a chiral molecule keeps its handedness.
    """
    centered = xyz - xyz.mean(axis=0)
    *_, axes = np.linalg.svd(centered, full_matrices=True)
    # An axis can point either way: choose, so that the same input looks the same
    largest = np.argmax(np.abs(axes), axis=1)
    axes = axes * np.sign(axes[range(3), largest])[:, None]
    if np.linalg.det(axes) < 0:
        axes[2] *= -1
    (cos_x, cos_y), (sin_x, sin_y) = np.cos(TILT), np.sin(TILT)
    about_x = np.array([[1, 0, 0], [0, cos_x, -sin_x], [0, sin_x, cos_x]])
    about_y = np.array([[cos_y, 0, sin_y], [0, 1, 0], [-sin_y, 0, cos_y]])
    return centered @ (about_x @ about_y @ axes).T


def _ball(center: np.ndarray, radius: float, symbol: str) -> str:
    return (
        f'<circle cx="{center[0]:.3f}" cy="{center[1]:.3f}" r="{radius:.3f}" '
        f'fill="url(#{symbol})" stroke="{OUTLINE}" stroke-width="0.03"/>'
    )


def _stick(start: np.ndarray, end: np.ndarray, color: str, *, is_dashed: bool) -> str:
    """Return half a bond: an outline, its color, and a highlight along it."""
    path = (
        f'x1="{start[0]:.3f}" y1="{start[1]:.3f}" x2="{end[0]:.3f}" y2="{end[1]:.3f}"'
    )
    if is_dashed:
        return (
            f'<line {path} stroke="{OUTLINE}" stroke-width="{STICK_WIDTH / 2}" '
            'stroke-dasharray="0.14 0.1"/>'
        )
    lines = ((OUTLINE, STICK_WIDTH + 0.06, 1), (color, STICK_WIDTH, 1))
    highlight = ("#ffffff", STICK_WIDTH / 3, 0.45)
    return "".join(
        f'<line {path} stroke="{stroke}" stroke-width="{width:.3f}" '
        f'stroke-opacity="{opacity}"/>'
        for stroke, width, opacity in (*lines, highlight)
    )


def _gradient(symbol: str) -> str:
    """Return the shading of an element's balls: lit from the upper left."""
    color = COLORS.get(symbol, OTHER_COLOR)
    return (
        f'<radialGradient id="{symbol}" cx="0.35" cy="0.3" r="0.75">'
        f'<stop offset="0" stop-color="{_mix(color, 255, 0.7)}"/>'
        f'<stop offset="0.45" stop-color="{color}"/>'
        f'<stop offset="1" stop-color="{_mix(color, 0, 0.4)}"/></radialGradient>'
    )


def _mix(color: str, target: int, amount: float) -> str:
    """Return a color moved toward white (255) or black (0)."""
    channels = (int(color[i : i + 2], 16) for i in (1, 3, 5))
    return "#" + "".join(f"{round(c + (target - c) * amount):02x}" for c in channels)
