# External CLIs: design

A declarative, schema-driven mechanism for integrating third-party CLI
tools so the agent can install, configure, and invoke them via the same
`<my_extensions>` block it sees for our own Python subpackages.

## The problem

Third-party CLIs have wildly different configuration models:

* Some accept everything from env vars (`NTFY_TOPIC`, `RESTIC_REPOSITORY`).
* Some read a native config file (`ntfy` reads `default-host` from
  `~/.config/ntfy/client.yml`; no env var exists for it).
* Some are mixed (auth via env, server via config file).
* Some have *dangerous* defaults (ntfy publishes to `https://ntfy.sh`
  by default; calling `my-ntfy publish msg` without configuring a
  server leaks the message to a public chat tier).

The agent sees one flat list under `<my_extensions>` —
`genesis`, `memory`, `web`, ... — and expects to invoke every entry
the same way (`<name> <cmd>` or `my-extensions <name> <cmd>`). We needed
a way to bridge wildly different upstream conventions into that one
shape, with safety guards for the dangerous-defaults cases.

## Goals

* **Declarative.** A new third-party CLI is one YAML entry, no Python
  per-CLI, no `pi.registerTool`-style extension boilerplate.
* **Uniform from the agent's perspective.** Every adopted CLI shows up
  in the same `<my_extensions>` snapshot, with the same `{name,
  description, paired skills, commands}` shape.
* **Per-workspace config.** Match the genesis/gmail convention:
  `<cwd>/.pi/<name>-config.yaml` (chmod 600, project-scoped).
* **Safety guard against destructive defaults.** Required fields
  prevent accidental use before the user has explicitly opted in.
* **Idempotent install.** `bash install.sh` is safe to re-run; it
  uses `command -v` post-checks and only generates a wrapper when
  none exists.

## Non-goals

* **Not a security boundary.** The wrapper `exec`s the upstream
  binary; it does not sandbox. The user is still trusting the
  upstream.
* **Not an auto-upgrade mechanism.** Upstream upgrades don't fire
  the installer; the user re-runs `bash install.sh` after editing
  `install.command`.
* **Not a wrapper for every CLI in the world.** We adopt CLIs we use
  frequently or whose defaults are dangerous enough to warrant a
  guard; incidental ones stay un-adopted.

## Architecture

Five pieces, each with a single responsibility:

| Piece | Responsibility | Lives in |
|---|---|---|
| **Catalog** | Declarative source of truth | `external-clis.yaml` (committed) → deployed to `~/.pi/agent/external-clis.yaml` |
| **Install orchestrator** | Run `install.command` per entry; emit `my-<name>` wrappers | `my-extensions external install` (calls from `bash install.sh`) |
| **Schema layer** | Validate the YAML; render the wrapper body | `src/my_extensions/external/loader.py` |
| **Per-workspace config operators** | `show` / `get` / `set` / `unset` | `src/my_extensions/external/cli.py` |
| **Runtime wrapper** | Translate per-workspace config → env vars + temp client.yml; refuse if required fields missing; `exec` upstream | `~/.local/bin/my-<name>` (bash, generated) |
| **Snapshot merger** | Merge external-CLI entries into the umbrella's `Subpackages:` section for the agent | `src/my_extensions/cli.py` (`info` command) |

The dataflow at a call to `my-ntfy publish "msg"`:

```
agent types:  my-ntfy publish "msg"
                   │
                   ▼
┌─────────────────────────────────────────────────────────────┐
│ ~/.local/bin/my-ntfy                                       │
│                                                             │
│  0. # Help branch (--help / -h before any "--" terminator)  │
│     printf '%s\n' "$HELP_BANNER"                            │
│     exec /abs/path/to/ntfy "$@"   # upstream help follows  │
│  1. cat <pwd>/.pi/ntfy-config.yaml | while read line         │
│     case "$key" in                                          │
│       default_host)  echo "default-host: $val" >> TMP_YML  │
│       default_topic) export NTFY_TOPIC="$val"               │
│       default_token) echo "default-token: $val" >> TMP_YML  │
│     esac                                                    │
│  2. # Safety guard: every required field flag set?          │
│     for r in default_host; do                              │
│       [[ -n ${REQUIRED_SET[$r]+x} ]] || missing+=("$r")     │
│     done                                                    │
│     (( ${#missing[@]} > 0 )) && { print + exit 2 }          │
│  3. export NTFY_CONFIG="$TMP_YML"                            │
│  4. trap 'rm -f "$TMP_YML"' EXIT                             │
│  5. exec /abs/path/to/ntfy "$@"                              │
└─────────────────────────────────────────────────────────────┘
                   │
                   ▼
  ntfy reads default-host from $NTFY_CONFIG, reads $NTFY_TOPIC,
  publishes to https://<user-host>/<user-topic-or-"msg">
```

For a normal call the user's invocation looks identical to invoking
the upstream binary directly — same argv, same exit codes, same
output.

For a help call the wrapper adds one surface: the banner. It tells
the agent that `my-ntfy` is a *generated wrapper* around the real
`ntfy` binary, which binary that is, where the per-workspace config
lives, which settings the wrapper pre-fills (and how to change them),
and the CLI-specific usage lore from the catalog. The upstream's own
help follows the banner, so nothing is hidden.

## Schema: `as_env` vs `as_client_yml`

Each field gets exactly one mechanism. The choice is determined by
what the upstream binary actually reads from:

| Setting type | Mechanism | Example (ntfy) |
|---|---|---|
| Upstream reads from env var | `as_env: <ENV_VAR>` | `default_topic` → `NTFY_TOPIC` |
| Upstream reads only from a config file | `as_client_yml: <key>` | `default_host` → `default-host` (no env var exists for this) |

Field names in the catalog are snake_case (our schema convention);
the catalog's `as_client_yml` value is the kebab-cased native key
the upstream expects. The wrapper translates via the lookup; the
catalog itself remains readable as Python-ish YAML.

### Why not just one mechanism?

Env vars alone can't redirect ntfy to a self-hosted server — there
is no `NTFY_HOST` env var. The `--config <path>` flag works, but
it's per-subcommand on most CLIs, so wrapping it ahead of the
user's subcommand yields `flag provided but not defined`. The
`NTFY_CONFIG` env var is ntfy's cleanest solution.

A `client.yml`-only mechanism couldn't auto-fill `publish`'s
positional topic when the agent omits it (`default-topic` in
client.yml is documented but does **not** auto-fill in practice —
verified at runtime). The `NTFY_TOPIC` env var is the only thing
that does.

So both mechanisms live in the schema, and the wrapper honours
either or both for a given entry. The docs in `external-clis.md`
spell out the exact keys + mechanism choices for each shipped
entry.

## The wrapper help banner

The wrapper intercepts `--help` / `-h` (exact tokens, stopping at a
`--` option terminator) and prints a banner before handing over to
the upstream binary with the argv unchanged.

The banner has two layers:

| Layer | Source | Content |
|---|---|---|
| Mechanical | generated from the catalog entry | wrapper identity (`my-<name>` is a generated wrapper around `<name>`), resolved binary path, per-workspace config location, one line per field (name + mapping mechanism + required/secret markers), the safety guard + remediation command |
| Usage notes | hand-authored `usage_notes` in the catalog entry | the CLI-specific lore the upstream's help can't state (e.g. "pass a tag with `--tag`, never inside the message body"; "the topic is pre-set via `NTFY_TOPIC` and is configurable per workspace") |

The split matters:

* The **mechanical** layer is generated for every wrapped CLI from
  metadata the catalog already carries. A new entry gets it for free —
  no code change, no per-CLI Python.
* The **usage** layer is the one hand-maintained part. It is where
  CLI-specific lore lives ("the topic argument is optional because
  the wrapper exports `NTFY_TOPIC`"), and it can drift from upstream
  behaviour — the same drift risk the hand-maintained subcommand
  descriptions carry.

Two invariants:

* **No configured values.** The banner is built from catalog metadata
  only. It never reads the per-workspace config, so the host URL, the
  topic and the token can never leak into the help output. Field
  names and mechanisms are printed; values are not.
* **Help is always safe.** The branch runs before the config is read
  and before the safety guard, so `--help` works before the required
  fields are configured, and it never performs a publish or any other
  network operation.

## Wrapper mechanics (in order)

0. **Help branch.** If the argv contains `--help` / `-h` (before any
   `--` terminator), print the banner and `exec "$REAL_BIN" "$@"`.
   No temp file is created, no config is read, the guard does not
   run, and the upstream's own help follows the banner.
1. **Resolve the config path.** `<pwd>/<catalog.config.path>` (relative
   to the caller's working directory, but absolute via `$(pwd)`).
2. **Walk the YAML, line by line.** Skip blanks and `#` comments.
   For each `<key>: <value>` line, look up the field and apply
   its declared mechanism.
3. **For `as_client_yml` fields:** append `kebab-key: value` to a
   `mktemp`-style temp file. Strip YAML quote-stripping artefacts if
   present.
4. **For `as_env` fields:** `export VAR="$val"`.
5. **Safety guard.** For each `required: true` field, set a
   `REQUIRED_SET[name]=1` flag inside the case-arm. After the read
   loop, scan required fields; if any is unset, print all missing
   fields + a remediation hint and exit 2.
6. **Wire the temp config to the binary.** `export NTFY_CONFIG=…`
   (or whatever env var the binary uses — see *Extension surface*
   below for adding more).
7. **Clean up.** `trap 'rm -f "$TMP_CONFIG"' EXIT`.
8. **Exec.** `exec "$REAL_BIN" "$@"` — verbatim argv, so the
   user's invocation looks and behaves identical to direct
   invocation.

`set -e` is on; any earlier failure aborts with the partially-built
temp config cleaned up by the trap.

## Safety guard

`required: true` is the contract that prevents silent fallback to
upstream defaults. A field with `required: true` and no value in
the per-workspace config causes the wrapper to exit 2 with a
remediation message:

```
$ my-ntfy publish "msg"
my-ntfy: refusing to exec — required field(s) unset in
/tmp/.pi/ntfy-config.yaml:
  - default_host
  Set with: external config ntfy set <field> <value>
$ echo $?
2
```

The binary is **not invoked**. No upstream call is made. This is
structurally how the public-server leak is prevented — the user
must `external config ntfy set default_host <url>` before any
publish can succeed.

Use `required: true` whenever the upstream's default for that
field is destructive (publishes data, modifies resources, costs
money). Don't use it for fields whose default is benign (e.g. a
log level that defaults to "INFO" is fine to leave unset).

## Trade-offs

| Trade-off | Why we picked this | Cost |
|---|---|---|
| Hand-maintained catalog | Lets us describe each CLI's config surface accurately without writing Python per CLI | Subcommand descriptions can drift from upstream; verify against the upstream's `--help` before relying on the snapshot |
| Generated help banner (mechanical layer) | Every wrapped CLI tells the agent what it is, what it pre-fills and how to reach the upstream — for free, from the catalog metadata | One more thing to keep in sync with the renderer; the banner repeats field names the agent can also read from `external config <name> show` |
| Hand-authored `usage_notes` (usage layer) | Carries the CLI-specific lore that upstream help cannot state (e.g. "the topic argument is optional because `NTFY_TOPIC` is exported") | Hand-maintained prose that can drift from upstream behaviour — same drift risk as the subcommand descriptions |
| Two mapping mechanisms | Covers the broader set of upstream CLIs (env-var-only, config-file-only, mixed) | More schema to learn; mistake is caught by schema validation (mutual exclusion) |
| `mktemp` per call | Avoids race conditions across concurrent calls; no stale-file cleanup chore | ~30 ms per call (mktemp + read of small YAML) |
| Hard-coded `NTFY_CONFIG` convention | ntfy is the first adopted CLI; using the env-var form avoids the per-subcommand `--config` flag issue | A future CLI whose config-via-env-var name differs (e.g. `MYCLI_CONFIG_FILE`) needs a per-entry override in the wrapper render |
| `mktemp` always emitted (even for env-var-only entries) | Simpler template; one code path for all wrap=true entries | Cosmetic noise in the wrapper script for `wrap=true` entries with empty `as_client_yml` mappings |

## Extension surface

Three places where future shape changes would land.

1. **New mapping mechanism.** Add a field key (e.g.
   `as_flag: --foo=BAR` for hard-coded CLI flags), extend
   `_parse_field` to accept it, and extend `render_wrapper` to
   emit a case-arm that prepends/inserts it. The schema-validation
   mutual-exclusion list would also need updating.
2. **New binary config-file convention.** Today the wrapper hard-
   codes `NTFY_CONFIG`. For a CLI that uses
   `MYCLI_CONFIG_FILE`, the render function should accept a
   per-entry override (e.g. `as_client_yml` carries an
   `env_var: MYCLI_CONFIG_FILE` key) and emit the right export.
3. **Skipping the wrapper entirely.** If a future entry should
   not generate `my-<name>` but instead require direct invocation,
   that's `wrap: false` — already supported. The entry still shows
   up in the snapshot under `<name>`, not `my-<name>`.

## What this design does not address

* **Secrets management.** `default_token` and similar are written
  to `<cwd>/.pi/<name>-config.yaml` with chmod 600, mirroring
  `genesis-tokens.json`. We do not integrate with macOS Keychain,
  GNOME Keyring, or `pass`.
* **Server URL pinning across hosts.** The wrapper is per-call;
  it does not detect that the user has moved from one self-hosted
  server to another. Operators track that via `external config
  <name> get default_host` / `set`.
* **Cross-CLI auditing.** Each entry is independent. We do not
  aggregate publish/subscribe history across entries.

## See also

* `docs/external-clis.md` — the schema reference + per-CLI examples.
* `docs/integrating-a-new-cli.md` — how to add a new entry (tutorial
  for agents + developers).
* `external-clis.yaml` — the canonical catalog.
* `src/my_extensions/external/` — the Python implementation.
