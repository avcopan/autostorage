"""A browser GUI for autostorage databases: `autostorage view my.db`.

Only the command is public; this package is not part of the Python API.
`database.py` reads a database without writing to it, `structures.py` and `search.py`
find what to show, `render.py` draws the static pictures, and `cli.py` is the
`autostorage view` command. `app.py` is the Streamlit app, with
its pages in `app_pages/`.
It needs the `gui` extra: `pip install autostorage[gui]`.
"""
