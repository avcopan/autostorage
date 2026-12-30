"""The search results: filters on the left, and one page of cards.

The address holds the whole search, so it can be bookmarked. Each widget is set from the
address before it is drawn, and writes its new value back when it changes.
"""

from collections import Counter
from collections.abc import Collection

import streamlit as st

from autostorage.gui.components import (
    TITLE_STYLE,
    current_algorithm,
    default_algorithm,
    open_database,
    reaction_card,
    structure_card,
)
from autostorage.gui.labels import algorithm_coverage, escape_markdown
from autostorage.gui.search import (
    REACTION_FACETS,
    STRUCTURE_FACETS,
    count_options,
    describe,
    find_reactions,
    find_structures,
    narrow,
    read_terms,
    sort_structures,
)

PAGE_SIZES = [10, 25, 50]
SORTS = {
    "formula": "Formula, then energy",
    "largest": "Most atoms",
    "smallest": "Fewest atoms",
}
FACET_TITLES = {
    "kind": "Kind",
    "level": "Level of theory",
    "program": "Program",
    "validated": "Validation",
    "reaction": "Reactions",
    "ts": "Transition state",
    "validation": "Validation",
}


def widget_key(name: str) -> str:
    """Return the key of the widget for a parameter of the address."""
    return f"results_{name}"


def write_param(name: str, default: object = None) -> None:
    """Write a widget's new value to the address, and go back to the first page."""
    value = st.session_state[widget_key(name)]
    if value in (None, False, [], default):
        st.query_params.pop(name, None)
    else:
        st.query_params[name] = value if isinstance(value, list) else str(value)
    st.query_params.pop("page", None)


def write_page(key: str) -> None:
    """Write the chosen page to the address."""
    st.query_params["page"] = str(st.session_state[key])


def read_choice[T](name: str, options: Collection[T], default: T) -> T:
    """Set a widget to its value in the address, or else to `default`."""
    text = st.query_params.get(name)
    value = next((option for option in options if str(option) == text), default)
    st.session_state[widget_key(name)] = value
    return value


def show_facet(name: str, counts: Counter[str], chosen: list[str]) -> None:
    """Show the options of a filter, the most common first, with their counts."""
    st.session_state[widget_key(name)] = chosen
    st.pills(
        FACET_TITLES[name],
        sorted(counts, key=lambda option: (-counts[option], option)),
        selection_mode="multi",
        format_func=lambda option: f"{escape_markdown(option)} ({counts[option]})",
        key=widget_key(name),
        on_change=write_param,
        args=(name,),
    )


database = open_database()
st.html(TITLE_STYLE)
query = st.query_params.get("q", "")
terms = read_terms(query)
coverage = algorithm_coverage(database.data)
algorithm = current_algorithm(database)

with_pseudo = st.query_params.get("pseudo") == "True"
found_structures = [
    s
    for s in find_structures(database.structures.values(), terms)
    if with_pseudo or not s.is_pseudo
]
found_reactions = find_reactions(database.reactions.values(), terms)

if terms:
    everything = database.structures.values()
    readings = [
        f"**{escape_markdown(term.text)}** as {describe(term, everything)}"
        for term in terms
    ]
    st.markdown(f"Searched for {', and '.join(readings)}.")

show = read_choice("show", ["structures", "reactions"], "structures")
totals = {"structures": len(found_structures), "reactions": len(found_reactions)}
st.segmented_control(
    "Show",
    list(totals),
    format_func=lambda name: f"{name.capitalize()} ({totals[name]})",
    key=widget_key("show"),
    required=True,
    label_visibility="collapsed",
    on_change=write_param,
    args=("show", "structures"),
)
is_structures = show == "structures"

facets = STRUCTURE_FACETS if is_structures else REACTION_FACETS
chosen = {name: st.query_params.get_all(name) for name in facets}
structures, reactions = [], []
if is_structures:
    counts = count_options(found_structures, STRUCTURE_FACETS, chosen)
    structures = narrow(found_structures, STRUCTURE_FACETS, chosen)
else:
    counts = count_options(found_reactions, REACTION_FACETS, chosen)
    reactions = narrow(found_reactions, REACTION_FACETS, chosen)
total = len(structures) + len(reactions)

with st.sidebar:
    if coverage:
        read_choice("algorithm", coverage, algorithm)
        st.selectbox(
            "Identity in titles",
            list(coverage),
            format_func=lambda name: (
                f"{name} ({coverage[name]} of {len(database.structures)})"
            ),
            key=widget_key("algorithm"),
            on_change=write_param,
            args=("algorithm", default_algorithm(coverage)),
            help="The identity algorithm whose value follows each formula. It also "
            "groups the results, but doesn't change which are found.",
        )
    for name in facets:
        if counts[name]:
            show_facet(name, counts[name], chosen[name])
    if is_structures:
        st.session_state[widget_key("pseudo")] = with_pseudo
        st.checkbox(
            "Include pseudo points",
            key=widget_key("pseudo"),
            on_change=write_param,
            args=("pseudo",),
        )

if not total:
    if any(chosen.values()):
        st.info(f"No {show} pass these filters.")
    elif terms:
        other = "reactions" if is_structures else "structures"
        st.info(
            f"No {show} match. You can search by formula, SMILES, InChI, method, "
            "basis, program, calculation type or ID, but not by names like butane."
            + (f" There are matching {other}." if totals[other] else "")
        )
    else:
        st.info(f"This database has no {show}.")
    st.stop()

size = read_choice("size", PAGE_SIZES, PAGE_SIZES[0])
page_count = -(-total // size)
page_text = st.query_params.get("page", "")
page = min(max(int(page_text), 1), page_count) if page_text.isdecimal() else 1
start = (page - 1) * size
stop = min(start + size, total)

with st.container(
    horizontal=True, vertical_alignment="bottom", horizontal_alignment="distribute"
):
    st.markdown(f"**{start + 1}–{stop}** of {total}", width="content")  # noqa: RUF001
    with st.container(horizontal=True, width="content"):
        sort = "formula"
        if is_structures:
            sort = read_choice("sort", SORTS, "formula")
            st.selectbox(
                "Sort by",
                list(SORTS),
                format_func=SORTS.__getitem__,
                key=widget_key("sort"),
                width=220,
                on_change=write_param,
                args=("sort", "formula"),
            )
        st.selectbox(
            "Per page",
            PAGE_SIZES,
            key=widget_key("size"),
            width=100,
            on_change=write_param,
            args=("size", PAGE_SIZES[0]),
        )

# Only this page's structures are drawn
for structure in sort_structures(structures, algorithm, sort)[start:stop]:
    structure_card(structure, algorithm, database)
for reaction in reactions[start:stop]:
    reaction_card(reaction, algorithm, database)

if page_count > 1:
    # A key per page, since this widget can't be set from the address like the others
    key = f"results_page_{page}"
    st.pagination(page_count, default=page, key=key, on_change=write_page, args=(key,))
