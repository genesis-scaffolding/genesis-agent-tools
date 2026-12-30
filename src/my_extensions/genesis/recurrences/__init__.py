"""Internal package for the ``genesis recurrences`` CLI subcommand.

The recurrence-series endpoints are a distinct editing surface from
ordinary task CRUD: a series owns the schedule while each materialized
occurrence owns content and lifecycle. Keeping the four commands in
their own package makes that boundary explicit and keeps the main
``genesis/cli.py`` module from growing further.
"""
