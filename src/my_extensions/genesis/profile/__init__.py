"""Internal package for the ``genesis profile`` CLI subcommand.

Not a registered subpackage of the ``my-extensions`` umbrella — this
is plumbing for the genesis CLI itself, advertised only as part of
``genesis profile ...``. Lives next to :mod:`overview` so the
``genesis`` package stays self-contained.

Why a subpackage at all rather than dropping ``profile_app`` straight
into :mod:`genesis.cli`? Same reason :mod:`overview` lives in its own
file: the CLI surface area is large enough that splitting keeps
``genesis/cli.py`` readable, and the helpers (target validation,
common error rendering) want a place to live that doesn't import
``typer`` at module scope.
"""
