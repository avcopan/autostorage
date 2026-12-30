"""2D drawings of graphs, as SVG."""

import logging

import protomol
from protomol._display import _svg

logger = logging.getLogger(__name__)


def graph_svg(graph: protomol.AnyGraph, *, numbered: bool = False) -> str | None:
    """Return protomol's drawing of a graph, or `None` if it can't be drawn.

    This is the only use of protomol's private `_svg`: its public `display` draws only
    in Jupyter, and `_repr_svg_` can't number the atoms.

    Args:
        graph: Graph.
        numbered: If `True`, label atoms by index.
    """
    try:
        return _svg(graph, atom_indices=numbered)
    except Exception:  # a graph that can't be drawn must not take the page down
        logger.exception("Could not draw a graph")
        return None
