"""One reaction: its two sides around the transition state, and its validations."""

import uuid

import streamlit as st

from autostorage.gui.components import (
    current_algorithm,
    identity_label,
    open_database,
    raw_record_link,
    show_step,
)

database = open_database()
try:
    reaction = database.reactions.get(uuid.UUID(st.query_params.get("id", "")))
except ValueError:
    reaction = None
if reaction is None:
    st.error("There is no reaction with this ID in the database.")
    st.stop()
algorithm = current_algorithm(database)

st.header(reaction.text(lambda s: s.formula), anchor=False)
st.markdown(reaction.text(lambda s: identity_label(s, algorithm)))
st.caption(str(reaction.id))
show_step(reaction.record, database)
raw_record_link("step", reaction.id, "Show raw record")
