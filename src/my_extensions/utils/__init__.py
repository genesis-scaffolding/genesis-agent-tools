"""Internal helpers shared between subpackages.

This module is NOT a subpackage: it has no CLI, no METADATA, and is not
listed in ``my_extensions.SUBPACKAGES``. Subpackages import these helpers
for HTTP, filesystem, path resolution, and rendering concerns that show up
in more than one place.

Public surface (re-exported here for short imports):

    from my_extensions.utils import polite_fetch, write_json, ...

Or per-module:

    from my_extensions.utils.http import polite_fetch
"""
