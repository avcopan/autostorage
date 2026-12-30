"""2D drawings of graphs, as SVG."""

import logging
import re

import protomol
from protomol._display import _svg

logger = logging.getLogger(__name__)


def graph_svg(
    graph: protomol.AnyGraph, *, numbered: bool = False, transparent: bool = False
) -> str | None:
    """Return protomol's drawing of a graph, or `None` if it can't be drawn.

    This is the only use of protomol's private `_svg`: its public `display` draws only
    in Jupyter, and `_repr_svg_` can't number the atoms.

    Args:
        graph: Graph.
        numbered: If `True`, label atoms by index.
        transparent: If `True`, leave out the white background.
    """
    try:
        svg = _svg(graph, atom_indices=numbered)
    except Exception:  # a graph that can't be drawn must not take the page down
        logger.exception("Could not draw a graph")
        return None
    # The background is the first shape drawn
    return re.sub(r"<rect [^>]*>\s*</rect>", "", svg, count=1) if transparent else svg
