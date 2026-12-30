"""A temporary browser GUI for autostorage databases: `autostorage view my.db`.

A stopgap, to be replaced by a hand-written GUI; it is not part of the public API.
`labels.py` makes rows readable, `database.py` reads a database without writing to it,
`app.py` is the Streamlit page, and `cli.py` the `autostorage view` command.
They need the `gui` extra: `pip install autostorage[gui]`.
"""

try:
    import streamlit  # noqa: F401
except ModuleNotFoundError as err:
    if err.name != "streamlit":
        raise
    msg = "autostorage.gui needs extra dependencies: install `autostorage[gui]`."
    raise ModuleNotFoundError(msg, name="streamlit") from err
