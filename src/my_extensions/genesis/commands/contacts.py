"""Typer sub-app for ``genesis contacts ...``.

Command surface:

    genesis contacts list [--search-query ...] [--sort-by ...] [--order ...]
                          [--offset N] [--limit N] [--json]
    genesis contacts read <uid> [--json]
    genesis contacts create --name NAME [--given-name ...] [--family-name ...]
                             [--organization ...] [--title ...] [--nickname ...]
                             [--email ...] [--phone ...] [--url ...]
                             [--note ... | --note-file ...] [--birthday YYYY-MM-DD]
                             [--json]
    genesis contacts update <uid> [... same flags ...] [--clear-phones]
                             [--clear-emails] [--clear-urls] [--clear-note]
                             [--clear-birthday] [--json]
    genesis contacts delete <uid>

All subcommands share ``--cwd`` and ``--host``. Errors exit non-zero with
one line on stderr and never expose a traceback for an ordinary API or
input error.

The sub-app is grafted onto the root app by
:mod:`my_extensions.genesis.cli`.
"""

from __future__ import annotations

from datetime import date as _date
from pathlib import Path
from typing import Optional

import typer

from .._cli_helpers import (
    DEFAULT_PAGE_SIZE,
    _err,
    _print_or_json,
    _read_input,
    _resolve_client,
)
from ..api.client import GenesisAPIError
from ..formatters import format_contact_line, pagination_footer
from ..models import ContactCreateIn, ContactUpdateIn


app = typer.Typer(help="Contact commands.")


# ---------------------------------------------------------------------------
# contacts
# ---------------------------------------------------------------------------


@app.command("list")
def contacts_list(
    search_query: Optional[str] = typer.Option(None, "--search-query", help="Substring match across name, organization, nickname, emails."),
    sort_by: Optional[str] = typer.Option(None, "--sort-by"),
    order: Optional[str] = typer.Option(None, "--order", help="asc|desc"),
    offset: int = typer.Option(0, "--offset", help="Pagination offset (default: 0)."),
    limit: int = typer.Option(DEFAULT_PAGE_SIZE, "--limit", help=f"Page size (default: {DEFAULT_PAGE_SIZE})."),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """List contacts."""
    client = _resolve_client(cwd, host)
    try:
        out = client.list_contacts(
            search_query=search_query, sort_by=sort_by.split(",") if sort_by else None,
            order=order, offset=offset, limit=limit,
        )
    except GenesisAPIError as e:
        _err(str(e))

    if as_json:
        _print_or_json(
            {
                "items": [c.model_dump(mode="json") for c in out.items],
                "total": out.total,
                "offset": out.offset,
                "limit": out.limit,
            },
            True,
        )
        return

    if not out.items:
        typer.echo("No contacts found.")
        return
    for c in out.items:
        typer.echo(format_contact_line(c))
    typer.echo(
        pagination_footer(
            len(out.items), out.total, out.offset, out.limit,
            filters={"search_query": search_query, "sort_by": sort_by, "order": order},
        )
    )


@app.command("read")
def contacts_read(
    uid: str = typer.Argument(...),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Read one contact in full."""
    client = _resolve_client(cwd, host)
    try:
        contact = client.read_contact(uid)
    except GenesisAPIError as e:
        _err(str(e))
    if contact is None:
        _err(f"Contact {uid} not found.")

    if as_json:
        _print_or_json(contact.model_dump(mode="json"), True)
        return

    body = f"# Contact {contact.uid}: {contact.name}\n"
    meta = []
    if contact.organization:
        meta.append(f"**organization:** {contact.organization}")
    if contact.title:
        meta.append(f"**title:** {contact.title}")
    if contact.nickname:
        meta.append(f"**nickname:** {contact.nickname}")
    if contact.birthday:
        meta.append(f"**birthday:** {contact.birthday}")
    if meta:
        body += "\n" + "  \n".join(meta) + "\n"

    def _section(label: str, values: list[str]) -> None:
        nonlocal body
        body += f"\n**{label}:**\n"
        if values:
            for v in values:
                body += f"- {v}\n"
        else:
            body += "- (none)\n"

    _section("Phones", contact.phones)
    _section("Emails", contact.emails)
    _section("URLs", contact.urls)
    _section("Addresses", contact.addresses)
    if contact.note:
        body += f"\n**Note:**\n{contact.note}\n"
    typer.echo(body)


@app.command("create")
def contacts_create(
    name: str = typer.Option(..., "--name", help="Full name (required)."),
    given_name: Optional[str] = typer.Option(None, "--given-name"),
    family_name: Optional[str] = typer.Option(None, "--family-name"),
    organization: Optional[str] = typer.Option(None, "--organization"),
    title: Optional[str] = typer.Option(None, "--title"),
    nickname: Optional[str] = typer.Option(None, "--nickname"),
    email: list[str] = typer.Option([], "--email", help="Repeatable: each occurrence adds an email."),
    phone: list[str] = typer.Option([], "--phone", help="Repeatable: each occurrence adds a phone."),
    url: list[str] = typer.Option([], "--url", help="Repeatable: each occurrence adds a URL."),
    note: Optional[str] = typer.Option(
        None, "--note",
        help="Free-text note about the contact. Conflicts with --note-file.",
    ),
    note_file: Optional[Path] = typer.Option(
        None, "--note-file",
        help="Path to a file holding the contact note ('-' = stdin). "
             "Conflicts with --note.",
    ),
    birthday: Optional[str] = typer.Option(None, "--birthday", help="YYYY-MM-DD"),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Create a contact."""
    note = _read_input(
        note, note_file,
        flag_name="--note", file_name="--note-file",
    )
    body = ContactCreateIn(
        name=name,
        given_name=given_name,
        family_name=family_name,
        organization=organization,
        title=title,
        nickname=nickname,
        emails=list(email),
        phones=list(phone),
        urls=list(url),
        note=note,
        birthday=_parse_birthday(birthday),
    )
    client = _resolve_client(cwd, host)
    try:
        contact = client.create_contact(body)
    except GenesisAPIError as e:
        _err(str(e))
    if as_json:
        _print_or_json(contact.model_dump(mode="json"), True)
    else:
        typer.echo(f"Created contact [{contact.uid}]: {contact.name}")


@app.command("update")
def contacts_update(
    uid: str = typer.Argument(...),
    name: Optional[str] = typer.Option(None, "--name"),
    given_name: Optional[str] = typer.Option(None, "--given-name"),
    family_name: Optional[str] = typer.Option(None, "--family-name"),
    organization: Optional[str] = typer.Option(None, "--organization"),
    title: Optional[str] = typer.Option(None, "--title"),
    nickname: Optional[str] = typer.Option(None, "--nickname"),
    email: list[str] = typer.Option([], "--email", help="Repeatable; replaces the email list."),
    phone: list[str] = typer.Option([], "--phone", help="Repeatable; replaces the phone list."),
    url: list[str] = typer.Option([], "--url", help="Repeatable; replaces the URL list."),
    note: Optional[str] = typer.Option(
        None, "--note",
        help="Free-text note about the contact. Conflicts with --note-file.",
    ),
    note_file: Optional[Path] = typer.Option(
        None, "--note-file",
        help="Path to a file holding the contact note ('-' = stdin). "
             "Conflicts with --note.",
    ),
    birthday: Optional[str] = typer.Option(None, "--birthday", help="YYYY-MM-DD"),
    clear_phones: bool = typer.Option(False, "--clear-phones"),
    clear_emails: bool = typer.Option(False, "--clear-emails"),
    clear_urls: bool = typer.Option(False, "--clear-urls"),
    clear_note: bool = typer.Option(False, "--clear-note"),
    clear_birthday: bool = typer.Option(False, "--clear-birthday"),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Update a contact. Only provided fields change; list flags replace the list."""
    note = _read_input(
        note, note_file,
        flag_name="--note", file_name="--note-file",
    )
    # A value and its clear flag are mutually exclusive: the clear would
    # silently lose the value (or the other way round), so the conflict is
    # reported instead. Checked before the client is resolved so the
    # message is about the conflict, not about authentication.
    if note is not None and clear_note:
        _err("Pass either --note or --clear-note, not both.")
    if birthday and clear_birthday:
        _err("Pass either --birthday or --clear-birthday, not both.")
    if email and clear_emails:
        _err("Pass either --email or --clear-emails, not both.")
    if phone and clear_phones:
        _err("Pass either --phone or --clear-phones, not both.")
    if url and clear_urls:
        _err("Pass either --url or --clear-urls, not both.")
    # Only the fields the user supplied: under the API's patch
    # convention a null in the body CLEARS the field, so an unset field
    # must stay out of the body entirely. A deliberate clear is an
    # explicit null on the field (the list flags keep sending an empty
    # list, which already means "replace the list with nothing").
    payload: dict = {}
    if name is not None:
        payload["name"] = name
    if given_name is not None:
        payload["given_name"] = given_name
    if family_name is not None:
        payload["family_name"] = family_name
    if organization is not None:
        payload["organization"] = organization
    if title is not None:
        payload["title"] = title
    if nickname is not None:
        payload["nickname"] = nickname
    if email:
        payload["emails"] = list(email)
    elif clear_emails:
        payload["emails"] = []
    if phone:
        payload["phones"] = list(phone)
    elif clear_phones:
        payload["phones"] = []
    if url:
        payload["urls"] = list(url)
    elif clear_urls:
        payload["urls"] = []
    if note is not None:
        payload["note"] = note
    elif clear_note:
        payload["note"] = None
    if birthday:
        payload["birthday"] = _parse_birthday(birthday)
    elif clear_birthday:
        payload["birthday"] = None
    updates = ContactUpdateIn(**payload)
    client = _resolve_client(cwd, host)
    try:
        contact = client.update_contact(uid, updates)
    except GenesisAPIError as e:
        _err(str(e))
    if as_json:
        _print_or_json(contact.model_dump(mode="json"), True)
    else:
        typer.echo(f"Updated contact {uid}.")


@app.command("delete")
def contacts_delete(
    uid: str = typer.Argument(...),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
) -> None:
    """Delete a contact."""
    client = _resolve_client(cwd, host)
    try:
        ok = client.delete_contact(uid)
    except GenesisAPIError as e:
        _err(str(e))
    if not ok:
        _err(f"Contact {uid} not found.")
    typer.echo(f"Deleted contact {uid}.")


def _parse_birthday(value: Optional[str]) -> Optional[_date]:
    """Parse a ``YYYY-MM-DD`` birthday; ``_err`` on bad input."""
    if not value:
        return None
    try:
        return _date.fromisoformat(value)
    except ValueError:
        _err(f"Invalid birthday {value!r}; expected YYYY-MM-DD.")


