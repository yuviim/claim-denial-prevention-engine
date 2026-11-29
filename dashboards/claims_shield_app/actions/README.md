# actions/ — write statements (not under queries/)

Dash Server's `sql_smoke` probe validates every `queries/**/*.sql` by wrapping it in
`SELECT * FROM (...) WHERE 1=0`. That is the right check for reads, but a write statement
(`EXECUTE SCRIPT ...`) cannot be wrapped, so action statements live here instead.

They are covered by `udfs/test_actions.py`, which runs every action as the app user inside a
transaction and rolls it back. All business rules (BLOCK can never be submitted, REVIEW needs
a note, fixes are validated and re-scored) are enforced in the Lua scripts, not in the UI.
