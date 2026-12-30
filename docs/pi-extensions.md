# pi-extensions.yaml: pin-installing pi extensions

This repo declares the pi packages (npm or git sources) that should be
installed on every machine where `install.sh` runs. Each entry is a
**version-pinned** pi package spec, installed with `pi install <source>`
on a best-effort basis.

The goal: a fresh machine that runs `bash install.sh` ends up with the
same pi extensions, at the same versions, as every other machine.
Pinning is what makes that possible: without it, a re-install on a
different day could silently pull a newer (possibly breaking) release.

## File location

The committed source is at the repo root:

```
pi-extensions.yaml
```

The deployed copy lands at `~/.pi/agent/pi-extensions.yaml` (written by
`my-extensions piext install` when run against the repo file, and the
default read location for runtime commands such as `piext list`).

## Schema

```yaml
version: 1
extensions:
  - name: <identifier>          # required; lowercase, starts with a letter
    source: <pinned-spec>       # required; see pinning rules below
    description: <one-line>     # optional; free text, folded to one line
```

### Pinning rules (enforced)

The loader (`src/my_extensions/piext/loader.py`) rejects the whole
catalog if any entry is not pinned. This is schema enforcement, not a
convention: an unpinned source cannot reach `pi install`.

* **npm sources** must be `npm:<pkg>@<exact-version>` where the version
  is a literal `X.Y.Z` (an optional prerelease/build suffix is allowed,
  e.g. `@1.2.3-beta.1`). Rejected: no version, `@latest`, `@^1.2.3`,
  `@~1.2.3`, `@1.x`, any range.
* **git sources** must be `git:<repo>@<ref>` where the ref is a tag,
  branch, or commit. Rejected: no ref.

The pin matches what pi itself treats as immutable: an exact npm version
is not re-checked against the registry, and a git ref is not moved on
update. So a re-install is a no-op on the version axis, even if upstream
has published something newer.

## Install behaviour

`bash install.sh` calls `my-extensions piext install --catalog
<repo>/pi-extensions.yaml`, which runs `pi install <source>` per entry:

* **Best effort.** One failing entry is reported and the rest continue.
  A flaky registry or a bad pin on a fresh machine never aborts the
  whole install. The command exits non-zero if anything failed, and
  install.sh logs a one-line warning.
* **Idempotent.** Pinned specs do not move; re-runs reconcile in place.
  Installing a pinned spec where an earlier entry with the same package
  but a different (or missing) version exists replaces it in
  `~/.pi/agent/settings.json`.
* **Gated on the subpackage.** If `piext` is not on PATH (the
  `uv tool install -e .` step failed), the install is skipped with a
  hint rather than failing the script.

## CLI

The `piext` subpackage (direct binary or `my-extensions piext ...`):

```bash
piext install [--catalog PATH]   # install every entry (best effort)
piext list    [--catalog PATH]   # catalog entries + installed state
```

`piext list` parses `pi list` output and marks each catalog entry
installed / not installed, and reports pi packages that are present but
not in the catalog (installed by hand or from another source).

## Updating a pin

1. Find the new version (`npm view <pkg> versions`, or the repo's
   GitHub releases for git sources).
2. Edit the `source:` line in `pi-extensions.yaml` and commit.
3. On each machine, re-run `bash install.sh` (or just `piext
   install`). Because the spec changed, pi installs the new version.

Note the mirror image of the external-CLIs caveat: a machine that
already has *some* pinned version installed will not be upgraded by a
no-change re-run. Version movement always goes through an edit to this
file.

## Out of scope (v1)

* **No uninstall reconciliation.** `--clean` does not remove pi packages
  that have been dropped from this catalog (`pi remove <source>` would
  do it). The catalog is additive, like the external-CLIs catalog.
* **No project-scoped packages.** Entries install to the user scope
  (`~/.pi/agent/settings.json`), not per-project `.pi/settings.json`.
