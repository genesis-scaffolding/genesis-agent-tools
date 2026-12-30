"""Exception hierarchy for the personalize subpackage.

Every error here is a *user-visible* expected failure — auth missing,
file missing, ambiguous match, etc. The CLI catches these via the
return-type pattern in :mod:`storage` rather than raising, but the
classes exist so callers (and tests) that prefer exceptions have
something concrete to handle.

The hierarchy deliberately mirrors the TS source's error union types
in ``extensions/assistant/tools/file-ops.ts`` so ported callers can
translate one-for-one.
"""

from __future__ import annotations


class PersonalizeError(Exception):
    """Base class for all personalize errors."""


# ----- File-level errors ---------------------------------------------------


class FileMissingError(PersonalizeError):
    """No canonical file exists at the resolved path."""


class FileEmptyError(PersonalizeError):
    """The canonical file exists but its content is empty (after trim)."""


class InvalidFilenameError(PersonalizeError):
    """An explicit ``--filename`` was not a candidate for the target kind."""

    def __init__(self, kind: str, filename: str, candidates: list[str]) -> None:
        self.kind = kind
        self.filename = filename
        self.candidates = list(candidates)
        super().__init__(
            f'Invalid filename "{filename}" for {kind}; '
            f"expected one of: {', '.join(candidates)}"
        )


# ----- Edit errors ---------------------------------------------------------


class OldTextEmptyError(PersonalizeError):
    """Caller supplied an empty ``--old`` to ``edit``."""


class OldTextNotFoundError(PersonalizeError):
    """``--old`` did not occur in the canonical file."""


class AmbiguousMatchError(PersonalizeError):
    """``--old`` occurred multiple times and ``--global-replace`` was not set."""

    def __init__(self, target: str, count: int) -> None:
        self.target = target
        self.count = count
        super().__init__(
            f"oldText matches {count} places in {target} file; "
            "pass --global-replace to replace all"
        )


# ----- Version errors ------------------------------------------------------


class VersionNotFoundError(PersonalizeError):
    """No snapshot matches the supplied ``--version`` prefix."""

    def __init__(self, target: str, prefix: str) -> None:
        self.target = target
        self.prefix = prefix
        super().__init__(f"No version of {target} matches prefix {prefix!r}")


class AmbiguousVersionError(PersonalizeError):
    """More than one snapshot matches the supplied ``--version`` prefix."""

    def __init__(self, target: str, prefix: str, matches: list[str]) -> None:
        self.target = target
        self.prefix = prefix
        self.matches = list(matches)
        super().__init__(
            f"Version prefix {prefix!r} matches {len(matches)} "
            f"{target} snapshots: {', '.join(matches)}"
        )


class TargetNotVersionedError(PersonalizeError):
    """Caller asked for history/restore on ``info_hierarchy`` (not versioned)."""

    def __init__(self, target: str) -> None:
        self.target = target
        super().__init__(
            f"Target {target!r} is not versioned; "
            "no snapshots exist. Versioned targets: persona, profile, life_story."
        )
