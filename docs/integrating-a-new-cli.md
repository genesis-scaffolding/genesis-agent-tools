# Integrating a new external CLI

A tutorial for adding a new third-party CLI to the declarative
catalog (`external-clis.yaml`) so it shows up in the agent's
`<my_extensions>` snapshot, gets installed by `bash install.sh`, and
can be invoked via `my-<name> <cmd>`.

This doc walks you through one example end-to-end (ntfy). For
the rationale and architecture, see `docs/external-clis-design.md`.
For the schema reference, see `docs/external-clis.md`.

## When to add an entry

Add a new entry when:

* The user uses a third-party CLI frequently enough that the agent
  benefits from a stable snapshot entry for it.
* The CLI has destructive defaults (e.g. ntfy publishes to a public
  server) that benefit from a per-workspace config + required-field
  guard.
* The CLI supports per-workspace config (env vars or a config file)
  that the agent should be able to set automatically.

Don't add entries for one-off CLIs the agent rarely touches —
the cost of keeping the schema accurate over time outweighs the
saving.

## Pre-flight checklist

Before writing the YAML entry, gather:

| What you need | Where to find it | Why |
|---|---|---|
| Install method | Upstream docs / package repos | For `install.command` |
| Post-check command | A stable expression like `command -v <name>` | For `install.post_check` |
| Subcommand list | `<binary> --help` and per-subcommand `--help` | The agent's invocation surface; show only the commonly-used ones |
| Env-var-vs-config-file split | `<binary> <subcmd> --help` (look for `[<VAR>]` patterns) | Drives `as_env` vs `as_client_yml` choice |
| Default-host risk | "<binary>'s default behavior when no config is set" — test against a stub | Drives `required: true` |
| Usage lore the agent needs | `<binary> <subcmd> --help` + what the wrapper pre-sets | Drives the entry-level `usage_notes` block printed by `my-<name> --help` |

Tip: the **most-overlooked** discovery is which values the CLI
reads from env vars. ntfy exposes `$NTFY_TOPIC`, `$NTFY_TOKEN`,
`$NTFY_USER`, `$NTFY_CONFIG`. Most CLIs expose at least the auth
and log-level knobs this way. Walk through `<binary> <subcmd>
--help` and look for the `[<NAME>]` pattern at the end of each
flag description.

## Walkthrough: ntfy

The schema reference for ntfy lives in `external-clis.yaml`. This
section explains the design decisions behind each line.

### Step 1 — install (curl tarball from GitHub Releases)

ntfy distributes a static tarball per (OS, arch). Pin the URL via
the GitHub API so `latest` is not hard-coded.

```yaml
install:
  command: |
    set -e
    case "$(uname -m)" in
      x86_64)  arch=amd64 ;;
      aarch64) arch=arm64 ;;
      armv7l)  arch=armv7 ;;
      armv6l)  arch=armv6 ;;
      *) echo "unsupported ntfy arch: $(uname -m)" >&2; exit 1 ;;
    esac
    os=$(uname -s | tr '[:upper:]' '[:lower:]')
    if [[ "$os" == "darwin" ]]; then
      asset_pat="${os}_all"
    else
      asset_pat="${os}_${arch}"
    fi
    url=$(curl -fsSL https://api.github.com/repos/binwiederhier/ntfy/releases/latest \
          | python3 -c "import json,sys; r=json.load(sys.stdin); print(next((a['browser_download_url'] for a in r['assets'] if '${asset_pat}' in a['name'] and a['name'].endswith('.tar.gz')), ''))")
    if [[ -z "$url" ]]; then
      echo "no ntfy release asset matches ${os}/${arch}" >&2
      exit 1
    fi
    tmp=$(mktemp -d)
    curl -fsSL "$url" | tar -xz -C "$tmp"
    bin=$(find "$tmp" -maxdepth 2 -type f -name 'ntfy' | head -n1)
    if [[ -z "$bin" ]]; then
      echo "couldn't locate ntfy binary in tarball at $tmp" >&2
      ls -la "$tmp" >&2
      rm -rf "$tmp"
      exit 1
    fi
    install -m 0755 "$bin" "$HOME/.local/bin/ntfy"
    rm -rf "$tmp"
  post_check: "command -v ntfy"
```

Notes:

* `set -e` makes the install fail loudly on any partial step.
* The pattern matching against `asset_pat` accounts for ntfy's
  asset-naming (`linux_amd64`, `linux_arm64`, etc.) versus `uname
  -m` (`x86_64`, `aarch64`, etc.) — different vocabularies.
* `bin=$(find ...)` is needed because the tarball's contents sit
  inside a versioned subdirectory (`ntfy_2.28.0_linux_amd64/`), not
  at the root.

### Step 2 — wrap

`wrap: true` triggers `install.sh` to also generate `~/.local/bin/my-ntfy`.

### Step 3 — schema

The schema is the design-critical part. Three fields, each picked
deliberately:

```yaml
config:
  path: ".pi/ntfy-config.yaml"
  format: yaml
  fields:
    default_host:
      required: true
      example: "https://ntfy.example.com"
      as_client_yml: "default-host"
      # ↑ Required because ntfy's upstream default is https://ntfy.sh —
      #   the wrapper refuses to exec until the user picks a server.
      #   as_client_yml because ntfy has no $NTFY_HOST env var; the
      #   wrapper writes a temp client.yml and exports $NTFY_CONFIG.
    default_topic:
      as_env: "NTFY_TOPIC"
      # ↑ ntfy populates `publish`'s positional topic from this env var
      #   when the agent omits it. We do NOT use client.yml's
      #   ``default-topic`` for the same purpose — that field is
      #   documented but does NOT auto-fill the positional in practice.
    default_token:
      secret: true
      as_client_yml: "default-token"
      # ↑ Token auth goes through the same temp client.yml as
      #   default_host; the secret: true flag masks it in `show`/`get`
      #   operator output.
```

Field-name → mechanism mapping:

| Our field | Upstream mechanism | Why this mechanism |
|---|---|---|
| `default_host` | `client.yml` (`default-host:`) | ntfy only reads `default-host` from a file; no env var exists |
| `default_topic` | env var `$NTFY_TOPIC` | Only the env var auto-fills the publish positional |
| `default_token` | `client.yml` (`default-token:`) | ntfy supports both, but the env-var path makes secrets visible in process listings; prefer the file path for tokens |

### Step 4 — subcommands

List the subcommands the agent will commonly use, with one-line
descriptions. The agent sees these in the `<my_extensions>` block
and copy-pastes them.

```yaml
commands:
  - name: publish
    description: "Publish a message to a topic (my-ntfy publish [topic] [msg]). Set default_topic so the agent can't pick topics it shouldn't."
  - name: subscribe
    description: "Subscribe to a topic and stream messages (my-ntfy subscribe <topic>)."
  - name: list
    description: "List topics, subscriptions, or users (my-ntfy list [...])."
```

The description is a teach-by-example line for the agent. Anything
documented in the upstream `--help` should already be obvious; the
description adds the safety lore ("Set default_topic so the agent
can't pick topics it shouldn't.") that the upstream can't.

### Step 5 — usage notes for the agent (optional but recommended)

`usage_notes` is a free-text block the generated wrapper prints on
`--help`, right after the mechanical banner. Use it for the lore the
upstream's own help cannot state — the invocation shape the agent
must use, and any pre-set semantics the wrapper introduces:

```yaml
usage_notes: |
  Tags are a flag, not message text. Pass a tag with --tag (or --tags
  for several, comma-separated). Never write a bracketed tag into the
  message body:
    my-ntfy publish --tag warning "Build failed"

  The topic is pre-set: default_topic is exported as NTFY_TOPIC, so the
  topic argument is optional. This publishes to the configured topic:
    my-ntfy publish "Build failed"
  The topic is configurable per workspace:
    my-extensions external config ntfy set default_topic <topic>
```

Rules of thumb:

* Say what the wrapper does that the upstream binary does not: the
  wrapper identity, the pre-filled settings, the per-workspace
  configurability.
* Never put a configured value (host URL, token, topic) in the notes —
  the notes are static text printed verbatim.
* Keep it short. The mechanical banner already states what the
  wrapper is; the notes add what the agent needs to *call* it right.

### Step 6 — pair with a skill (optional)

If the CLI has workflow lore the agent needs (subcommand flags
worth knowing, idiomatic patterns, error recovery), add a skill at
`skills/<name>/SKILL.md` and list its directory name under
`skills:` in the catalog:

```yaml
skills:
  - ntfy
```

For ntfy this isn't strictly necessary at the moment — the catalog
description + the user's CLI knowledge covers it.

## Recipe: adding a new entry

Numbered, copy-pasteable.

1. **Read upstream.** Open the binary's docs; check `<binary>
   --help` and `<binary> <subcmd> --help` for every subcommand you
   plan to expose. Note the env-var vs config-file split (look for
   `[<VAR>]` patterns).
2. **Decide wrap.** Is per-workspace config valuable for this CLI?
   If yes, `wrap: true`. If the CLI is read-only or stateless and
   the agent should just invoke it, `wrap: false`.
3. **Pin the install method.** Write `install.command` +
   `install.post_check`. Make the script fail loudly (use `set -e`
   inside the heredoc).
4. **Declare the schema.** Each field is exactly one mechanism
   (`as_env` XOR `as_client_yml`). Mark destructive-default fields
   `required: true`. Mark sensitive fields `secret: true`.
5. **List commands.** Use short imperative descriptions; one line
   each. Bias toward commands the agent will realistically invoke.
6. **Write the usage notes.** Add an entry-level `usage_notes` block
   with the CLI-specific lore: how to pass a flag that belongs to the
   upstream, and which settings the wrapper pre-fills. See step 5 of
   the walkthrough above.
7. **Update `external-clis.yaml`.** Add the entry below existing
   ones (or wherever makes sense for the catalog).
8. **Run the unit tests.** `uv run pytest tests/external/`. The
   schema parser catches malformed entries; the wrapper renderer
   catches bad field name mappings.
9. **Run install dry-run.** `bash install.sh --update extensions
   --dry-run` confirms `my-extensions external install --catalog
   ...` will be invoked and what files it would generate.
10. **Install for real (when ready to test).** `bash install.sh
    --update extensions`. The wrapper script lands at
    `~/.local/bin/my-<name>` and is `chmod +x`.
11. **Smoke-test.** `my-<name> --help` prints the **wrapper banner
    first** (wrapper identity, config location, pre-filled settings,
    the catalog's usage notes) and the **upstream help second**. The
    banner must work even before the required fields are configured,
    and it must never print a configured value.
    `external config <name> show` renders the (empty) per-workspace
    config. Set a required field, retry.
12. **Confirm the agent's snapshot.** `my-extensions info` shows
    the new entry under the unified `Subpackages:` section with
    the `my-` prefix.
13. **Hand off.** Document any non-obvious decisions inline in the
    YAML (comments above the field) so future maintainers
    understand the choice.

## Decision flowchart

```
Does the CLI read config from env vars only?
  ├── Yes → use as_env
  │         (e.g. restic, gh, most "auth"-style knobs)
  └── No / mixed
      Does the CLI read config from a native file only?
        ├── Yes → use as_client_yml
        │         (e.g. ntfy default-host, default-token)
        └── Both → use both; pick the cleaner per-field
                  (e.g. ntfy: as_env for topic, as_client_yml for host+token)

Is the upstream default destructive (publishes data, deletes
  things, costs money)?
  ├── Yes → mark the corresponding field required: true
  │         The wrapper refuses to exec until the user sets it.
  └── No  → leave it optional; `set` it on demand.

Will the agent invoke this CLI without per-workspace state?
  ├── Yes → wrap: false
  │         (the agent sees `<name>` directly, no `my-` prefix,
  │          no temp client.yml, no safety guard)
  └── No  → wrap: true (the default)
```

## Pitfalls

These have all bitten in practice. Read the list before shipping.

* **`--config` is per-subcommand on most CLIs.** Trying to wrap
  `binary --config /tmp/foo.yml <subcmd>` fails with "flag provided
  but not defined" because the binary parses `--config` only AFTER
  parsing the subcommand. Use the binary's env-var equivalent
  (ntfy uses `NTFY_CONFIG`) instead. If the upstream doesn't expose
  one, you must generate a native config at the upstream's
  expected default path (`~/.config/<name>/client.yml`) — that's
  a future extension to this mechanism, not yet supported.
* **Asset-naming vs `uname -m`.** Many Go binaries use `linux_amd64`
  not `linux_x86_64`. Probe a release's `assets[]` JSON once and
  bake the mapping (or use the GitHub API + simple string match,
  as ntfy does).
* **`name` must match the installed binary basename.** install.sh
  resolves `command -v <name>` to find the binary at wrapper
  generation time. If `name: foo-bar` and the binary lands at
  `~/.local/bin/foo`, the wrapper can't find it. Either rename
  the binary in the install command or fix the catalog name.
* **Don't quote simple YAML values.** Heuristic-driven YAML
  quoting in `PerWorkspaceConfig._write` only quotes when needed
  (`: ` or ` #` in the value). Forcing quotes via `set` would
  be wrong — the round-trip recovery expects plain YAML.
* **The wrapper writes a temp file per call.** This is intentional
  but adds ~30 ms. Don't optimise by sharing persistent client.yml
  files — concurrent calls would race. If perf is a concern, run
  multiple `my-ntfy` invocations inside the wrapper (e.g. a
  `--batch` mode), but don't bypass the temp file.
* **Required fields with `required: true` but no `as_*` mapping.**
  The wrapper checks the field is populated in the YAML, but doesn't
  apply a runtime mechanism. Such a field would be picked up by
  `show`/`get` but never actually reach the binary. Use `required:
  true` only on fields that ALSO have `as_env` or `as_client_yml`.
* **`wrap: false` with no `config:` field.** The agent will not see
  config commands. That's the intended surface for read-only CLIs.
  But the entry still appears in the snapshot — verify with
  `my-extensions info`.
* **`usage_notes` is hand-authored prose.** It can drift from upstream
  behaviour (e.g. a flag renamed). The mechanical banner never drifts;
  the notes do — re-read them when the upstream's help changes.
  Never put a configured value in the notes: they are printed verbatim
  by `my-<name> --help`.

## Pre-commit checklist

Run through this list before asking for commit approval:

* [ ] `bash install.sh --update extensions --dry-run` shows the new
      entry being processed.
* [ ] `uv run pytest -q` is fully green, including
      `tests/external/test_loader.py` and `test_install_cli.py`.
* [ ] Manual `my-<name>` invocation with `default_host` unset
      exits 2 with the expected safety message.
* [ ] Manual `my-<name>` invocation with all required fields set
      passes through to the upstream binary.
* [ ] `my-<name> --help` prints the wrapper banner (identity +
      pre-filled settings + usage notes) followed by the upstream's
      help — and it does so even with the required fields unset.
* [ ] The banner contains no configured value (host, topic, token).
* [ ] `my-extensions info` shows the new entry under the
      `Subpackages:` section with the `my-` prefix.
* [ ] If the entry has `wrap: false`, spot-check that no
      `~/.local/bin/my-<name>` was created.
* [ ] Catalog comments explain non-obvious choices (asset-name
      mapping, mechanism picks, `required` rationale).
* [ ] The CI test count grew by a proportionate amount.

## See also

* `docs/external-clis.md` — schema reference + per-CLI examples.
* `docs/external-clis-design.md` — architecture + trade-offs.
* `external-clis.yaml` — the canonical catalog.
* `src/my_extensions/external/` — implementation.
* `tests/external/` — schema, render, safety-guard tests.
