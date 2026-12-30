"""The Streamlit app: a search page over a database, and a page per result.

Run by `autostorage view`, which passes the database path in `AUTOSTORAGE_GUI_DB`.
"""

import streamlit as st

# Absolute imports: Streamlit runs this file as a script, outside the package
from autostorage.gui.components import footer, open_database, search_bar
from autostorage.gui.labels import escape_markdown

st.set_page_config(page_title="AutoStorage", layout="wide")
page = st.navigation(
    [
        st.Page("app_pages/home.py", title="AutoStorage", default=True),
        st.Page("app_pages/results.py", title="Search results"),
        st.Page("app_pages/structure.py", title="Structure"),
        st.Page("app_pages/reaction.py", title="Reaction"),
        st.Page("app_pages/tables.py", title="Raw tables"),
    ],
    position="hidden",
)
database = open_database()  # stops here, with a message, if there is none
if page.url_path:  # the home page has a large search bar of its own
    home, bar = st.columns([1, 4], vertical_alignment="center")
    home.page_link("app_pages/home.py", label="**AutoStorage**", icon=":material/home:")
    with bar:
        search_bar()
if database.schema_warning:
    st.warning(escape_markdown(database.schema_warning), icon=":material/warning:")
page.run()
footer(database)
