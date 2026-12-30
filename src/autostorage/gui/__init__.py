"""A temporary browser GUI for autostorage databases: `autostorage view my.db`.

A stopgap, to be replaced by a hand-written GUI; it is not part of the public API.
`labels.py` makes records readable, `database.py` reads a database without writing to
it, `app.py` is the Streamlit page, and `cli.py` the `autostorage view` command.
The page needs the `gui` extra: `pip install autostorage[gui]`.
"""
