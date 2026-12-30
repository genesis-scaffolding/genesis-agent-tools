"""Pure validators for the tags and backlog states the CLI writes.

The rules live here, in one pure module, so the command layer can
refuse a bad input **before** any request goes on the wire: an agent
that writes ``state:state:planned`` gets one line on stderr and no
request at all, instead of a corrupt tag in the store.

Pure by construction: no client, no network, no printing. A bad input
raises :class:`ValueError` with an agent-facing message, and the
command module turns it into the CLI's one-line error (the same
contract :mod:`my_extensions.genesis.commands.task_bodies` uses).

The rules:

- A tag carries no comma. The tags ride as one comma-separated
  ``X-TAGS`` property, so a tag with a comma would come back as two.
- A tag is not empty.
- A ``state:`` tag carries a state after the prefix (``state:`` alone
  is refused).
- A tag does not repeat the ``state:`` prefix (``state:state:x``).

The vocabulary of the states lives in the project's ``backlog.states``,
which holds the **bare** names (``planned``); the tag carries the
prefix (``state:planned``).
"""

from __future__ import annotations


#: The prefix a backlog state's tag carries.
#:
#: The source of truth is the SPA's
#: ``genesis-productivity/webui/src/lib/backlogState.ts``
#: (``BACKLOG_STATE_TAG_PREFIX``). The CLI hard-codes it so a tag
#: written here reads the same in the task table and in the task's own
#: page; the validators below refuse the doubled form, so a drift
#: between the two repos cannot silently corrupt a tag.
STATE_TAG_PREFIX = "state:"


#: The message for an input that already carries the state prefix.
#:
#: The CLI's ``--state`` takes the bare name; the tag carries the
#: prefix. An input that carries the prefix would double it. The
#: message names the bare state and the tag to write instead, so the
#: agent can correct the call without reading the source.
_PREFIX_MESSAGE = (
    "a state must not carry the {prefix} prefix: pass the bare state "
    "({bare}), or set the tag {prefix}{bare} directly."
)


def _reject_empty(value: str, what: str) -> str:
    """Refuse a value that carries nothing."""
    if not value.strip():
        raise ValueError(f"a {what} must not be empty.")
    return value


def _reject_comma(value: str, what: str) -> str:
    """Refuse a value that carries the separator of the storage encoding.

    The tags ride as one comma-separated ``X-TAGS`` property and the
    backlog states as one comma-separated ``X-BACKLOG-STATES``
    property. A value with a comma would be split into two on the way
    in and would come back as two values, so the CLI refuses it.
    """
    if "," in value:
        raise ValueError(
            f"a {what} must not carry a comma: the comma separates the "
            "values in the storage encoding."
        )
    return value


def _reject_doubled_prefix(tag: str) -> str:
    """Refuse a state tag that repeats the ``state:`` prefix."""
    if tag.startswith(STATE_TAG_PREFIX * 2):
        raise ValueError(
            f"a tag must not repeat the {STATE_TAG_PREFIX} prefix: {tag!r}."
        )
    return tag


def validate_tags(tags: list[str]) -> None:
    """Validate the tags the CLI is about to write.

    Raises :class:`ValueError` with an agent-facing message naming the
    correct form. Called before the client is used, so an invalid tag
    costs no request.
    """
    for tag in tags:
        if not isinstance(tag, str):
            raise ValueError(f"a tag must be a string, got {type(tag).__name__}.")
        _reject_empty(tag, "tag")
        _reject_comma(tag, "tag")
        _reject_doubled_prefix(tag)
        if tag.startswith(STATE_TAG_PREFIX) and not tag[len(STATE_TAG_PREFIX) :]:
            raise ValueError(
                f"a {STATE_TAG_PREFIX} tag must carry a state: {tag!r}."
            )


def validate_states(states: list[str]) -> None:
    """Validate the backlog states the CLI is about to write.

    The states are the **bare** names (``planned``), the same
    vocabulary the task's state tag is built from. The same emptiness
    and comma rules as the tags apply.
    """
    for state in states:
        if not isinstance(state, str):
            raise ValueError(
                f"a backlog state must be a string, got {type(state).__name__}."
            )
        _reject_empty(state, "backlog state")
        _reject_comma(state, "backlog state")
        if state.startswith(STATE_TAG_PREFIX):
            bare = state[len(STATE_TAG_PREFIX) :]
            raise ValueError(
                _PREFIX_MESSAGE.format(prefix=STATE_TAG_PREFIX, bare=bare)
            )


def state_tag(state: str) -> str:
    """Build the state tag of a bare state name.

    ``state_tag("planned")`` is ``"state:planned"``. An input that
    already carries the prefix is refused: the caller passed a tag
    where a bare state was asked for, and doubling the prefix would
    write a corrupt tag.
    """
    if not isinstance(state, str):
        raise ValueError(f"a state must be a string, got {type(state).__name__}.")
    if state.startswith(STATE_TAG_PREFIX):
        bare = state[len(STATE_TAG_PREFIX) :]
        raise ValueError(_PREFIX_MESSAGE.format(prefix=STATE_TAG_PREFIX, bare=bare))
    _reject_empty(state, "state")
    _reject_comma(state, "state")
    return f"{STATE_TAG_PREFIX}{state}"


def is_state_tag(tag: str) -> bool:
    """True when ``tag`` carries a backlog state.

    The state tag of a task is the whole ``state:<state>`` string; the
    state itself is the bare name after the prefix.
    """
    return tag.startswith(STATE_TAG_PREFIX) and bool(tag[len(STATE_TAG_PREFIX) :])


def state_name(tag: str) -> str:
    """The bare state a state tag carries.

    ``state_name("state:planned")`` is ``"planned"``. A tag that is
    not a state tag has no state, so the tag is returned unchanged.
    """
    if not is_state_tag(tag):
        return tag
    return tag[len(STATE_TAG_PREFIX) :]
