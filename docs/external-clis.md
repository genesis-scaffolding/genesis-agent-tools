# external-clis.yaml: declaring third-party CLIs

This repo supports a declarative catalog of third-party CLI tools that
should be installed alongside `my-extensions`. Each entry declares:

* How to install the binary.
* Whether `bash install.sh` should auto-run the install (default: yes).
* Whether to ship a `my-<name>` wrapper that applies the per-workspace
  config before exec'ing the underlying binary.
* The subcommand surface to advertise to the agent.

`bash install.sh` reads `external-clis.yaml` from the repo root and
runs each entry's install command (idempotent, gated by `post_check`)
plus wrapper generation in a single pass. The agent sees every entry
in `my-extensions info`'s merged "Subpackages" section, in the same
shape as our Python subpackages.

## File location

The committed source is at the repo root:

```
external-clis.yaml
```

`bash install.sh` copies it to `~/.pi/agent/external-clis.yaml` (the
deployed copy that runtime reads — `my-extensions info`, `external config`,
etc. — open).

## Schema

```yaml
version: 1
external:
  - name: <cli-name>           # required; lowercase + hyphen/underscore
    wrap: true                 # default: false. If true, install.sh also
                               #   deploys ~/.local/bin/my-<name>
    description: <one-line>    # required
    homepage: <url>            # optional
    install:
      command: |               # shell snippet; runs when post_check fails
        ...
      post_check: <expr>       # shell expression; exits 0 = installed
    config:                    # optional; per-workspace runtime config
      path: ".pi/<name>-config.yaml"   # relative to <cwd>
      format: yaml             # yaml | json  (v1: yaml only)
      fields:
        <our-field-name>:
          required: true|false
          example: "<value>"   # shown in `external config <name> show`
          secret: true|false   # masked in `show`/`get` output
          as_env: <ENV_VAR>    # wrapper sets this env var from the field
          # OR
          as_client_yml: <key> # wrapper writes the field into a temp
                               #   client.yml-style config; the wrapper
                               #   exports NTFY_CONFIG (so ntfy reads it).
                               #   Each field has exactly one of the two.
    commands:
      - name: <subcmd>
        description: <one-line>
    skills:
      - <skill-name>           # directory name under ~/.agents/skills/
    usage_notes: |             # optional; free text printed by the
                               #   wrapper's --help branch
      <usage lore for the agent>
```

### Required keys

* `version` (top level) — must be `1`.
* `external` (top level) — must be a list.
* For each entry:
  * `name`, `description`.
  * `install.command` and `install.post_check`.
  * `commands` (at least one subcommand; or empty list).
* For wrapped entries (`wrap: true`):
  * Real binary must be on PATH after install — install.sh resolves
    `command -v <name>` to find it for wrapper generation.

### Field constraints

* Entry names: `[a-z][a-z0-9_-]*` — match the upstream binary's basename.
* Command names: `[a-z][a-z0-9-]*`.
* Field names: `[a-z_][a-z0-9_]*` (snake_case, our schema convention).
* `as_env` values: `[A-Z_][A-Z0-9_]*` (env var identifier).
* `as_client_yml` values: `[a-z][a-z0-9_-]*` (kebab-case native config key).
* Each field has at most one of `as_env` / `as_client_yml` (mutually
  exclusive — each maps to one mechanism).
* No duplicate `as_env` or `as_client_yml` values across a single entry's fields.
* No duplicate entry names across the catalog.

### `usage_notes` (optional, entry level)

A free-text block printed by the generated wrapper's `--help` branch,
after the mechanical banner. It carries the CLI-specific usage lore
the upstream binary's own help cannot state — typically the shape of
the invocation the agent must use (e.g. "pass a tag with `--tag`,
never inside the message body").

Rules:

* Must be a string (or absent). A whitespace-only value is rejected.
* Outer whitespace is stripped; internal line breaks are preserved.
* It is **never** a place for configured values (host URLs, tokens,
  topics). The banner carries field *names* and *mechanisms* only.
* The text is embedded into the generated bash via `shlex.quote`, so
  shell metacharacters are inert.

### Why two mapping mechanisms

Use **env vars** when the binary reads the setting from the environment
(ntfy has `$NTFY_TOPIC`, `$NTFY_TOKEN`, `$NTFY_USER`, etc.). Use
**client.yml** when the setting is only honoured from a config file
(ntfy has no `$NTFY_HOST`; it must read `default-host` from a
client.yml-style file or via `--config <path>`).

The wrapper handles both uniformly: it reads `<cwd>/<config.path>`,
emits a per-CLI temp file with the as_client_yml values, exports the
as_env values as env vars, points the binary at the temp file via the
`NTFY_CONFIG` env var (chosen because `--config` is per-subcommand
on most CLIs and can't be wired ahead of the user's command), then
exec's the binary with the user's argv verbatim.

## Required fields and the safety guard

If a field has `required: true`, the wrapper refuses to exec the
underlying binary until that field has a value. The wrapper exits
with code 2 and prints a clear remediation message. This is how we
prevent the agent from silently publishing to upstream-default
servers (e.g. ntfy's public `https://ntfy.sh`).

Example: `default_host` is required for ntfy, so the user must
explicitly pick a server before any publish can succeed.

```
$ my-ntfy publish "hello"
my-ntfy: refusing to exec — required field(s) unset in /tmp/.pi/ntfy-config.yaml:
  - default_host
  Set with: external config ntfy set <field> <value>
$ echo $?
2
```

## How install flows

For each entry in catalog order:

1. Run the entry's `install.post_check` (`bash -c '<expr>'`).
2. If it exits non-zero, run `install.command`. Re-run `post_check`.
3. If post_check still fails, log a `WARN:` line and continue.
4. If `wrap: true`, resolve the real binary on PATH and write the wrapper.

The whole step is idempotent — re-running `bash install.sh` is safe.

## Wrapper behavior (`wrap: true` entries)

`install.sh` writes `~/.local/bin/my-<name>`. At call time the wrapper:

0. If the argv contains `--help` / `-h` (before any `--` terminator):
   prints the wrapper banner (see below), then `exec`s the real binary
   with the argv unchanged so the upstream's own help follows. This
   branch runs *before* the config is read and *before* the safety
   guard, so help always works — even before the required fields are
   configured — and never publishes.
1. Reads `<pwd>/<config.path>` (snake_case keys, our format).
2. For each field with `as_env`: sets the env var on the child process.
3. For each field with `as_client_yml`: appends `<key>: <value>` to a
   generated ntfy-native config file (kebab-cased via the catalog mapping).
4. Exports `NTFY_CONFIG=<tmpfile>` so ntfy reads the temp config.
5. If any field is `required`, asserts it's populated. If not, exits 2.
6. `exec`s the real binary with the user's argv verbatim.

## The wrapper help banner

`my-<name> --help` prints a generated banner before the upstream's
help. The banner has two layers.

**The mechanical layer** is generated from the catalog entry itself —
the same metadata for every wrapped CLI, so the next CLI added gets
it for free:

```
=== my-ntfy wrapper ===
my-ntfy is a GENERATED WRAPPER around the real ntfy binary. It is not ntfy itself.
Always call my-ntfy (not ntfy): the wrapper applies the per-workspace settings below before running ntfy.
Wrapped binary: /home/user/.local/bin/ntfy
Per-workspace config: <cwd>/.pi/ntfy-config.yaml

Pre-filled settings (read from the per-workspace config above when present; the configured values themselves are never printed here):
- default_host: written to the generated client.yml as "default-host" (required)
- default_topic: exported as the environment variable NTFY_TOPIC
- default_token: written to the generated client.yml as "default-token" (secret; its value is not printed)

Safety guard: the wrapper refuses to run until these required fields are set: default_host.
Set a field with: my-extensions external config ntfy set <field> <value>
```

**The catalogue-authored layer** is the entry's `usage_notes` block,
printed after the mechanical part and before the upstream's help:

```
Tags are a flag, not message text. Pass a tag with --tag (or --tags
for several, comma-separated). Never write a bracketed tag into the
message body:
  my-ntfy publish --tag warning "Build failed"

The topic is pre-set: default_topic is exported as NTFY_TOPIC, so the
topic argument is optional. This publishes to the configured topic:
  my-ntfy publish "Build failed"
The topic is configurable per workspace:
  my-extensions external config ntfy set default_topic <topic>

=== ntfy help follows ===
```

The banner lists **field names, mapping mechanisms and
required/secret markers only**. It never reads, resolves or prints a
configured value: the host URL, the topic and the token stay in the
per-workspace config file and never reach the help output.

## Per-workspace config commands

`my-extensions external config <action> <name> [args…]`:

| Action | Effect |
|---|---|
| `show <name>` | Print the full per-workspace config (secrets masked). |
| `get <name> <key>` | Print one field's value (secrets masked). |
| `set <name> <key> <value>` | Set one field. Creates the file if absent. |
| `unset <name> <key>` | Clear one field (writes `key:` with empty value). |

The config file format is plain YAML: `key: value` lines, `#` comments,
no nesting. Only fields declared in the catalog's `config.fields` are
allowed — `set`/`unset` on unknown fields raise an error.

Example:

```yaml
# .pi/ntfy-config.yaml
default_host: https://ntfy.example.com
default_topic: alerts-team
# default_token:
```

## Examples

### Wrapped entry — ntfy with required server URL

```yaml
- name: ntfy
  wrap: true
  description: Cross-platform pub-sub push notification CLI.
  homepage: https://ntfy.sh
  install:
    command: |
      set -e
      case "$(uname -m)" in x86_64) arch=amd64 ;; aarch64) arch=arm64 ;;
        *) echo "unsupported: $(uname -m)" >&2; exit 1 ;; esac
      os=$(uname -s | tr '[:upper:]' '[:lower:]')
      url=$(curl -fsSL https://api.github.com/repos/binwiederhier/ntfy/releases/latest \
            | python3 -c "import json,sys; r=json.load(sys.stdin); print(next((a['browser_download_url'] for a in r['assets'] if '${os}_${arch}' in a['name'] and a['name'].endswith('.tar.gz')), ''))")
      tmp=$(mktemp -d)
      curl -fsSL "$url" | tar -xz -C "$tmp"
      bin=$(find "$tmp" -maxdepth 2 -type f -name 'ntfy' | head -n1)
      install -m 0755 "$bin" "$HOME/.local/bin/ntfy"
      rm -rf "$tmp"
    post_check: command -v ntfy
  config:
    path: .pi/ntfy-config.yaml
    format: yaml
    fields:
      default_host:
        required: true            # wrapper refuses until set
        example: "https://ntfy.example.com"
        as_client_yml: "default-host"
      default_topic:
        required: false
        example: "alerts-team"
        as_env: "NTFY_TOPIC"       # ntfy's env var for the publish positional
      default_token:
        required: false
        secret: true
        as_client_yml: "default-token"
  commands:
    - name: publish
      description: "Publish a message to a topic (my-ntfy publish [topic] [msg])."
    - name: subscribe
      description: "Subscribe and stream messages (my-ntfy subscribe <topic>)."
  usage_notes: |
    Tags are a flag, not message text. Pass a tag with --tag (or --tags
    for several, comma-separated). Never write a bracketed tag into the
    message body:
      my-ntfy publish --tag warning "Build failed"
```

Setup:

```
$ external config set ntfy default_host https://ntfy.example.com
$ external config set ntfy default_topic alerts-team
$ my-ntfy publish --tag warning "build failed"   # -> publishes to alerts-team; no random topic leak
```

`my-ntfy --help` prints the wrapper banner (what it wraps, what it
pre-fills, how to set the fields, how to pass a tag) followed by
ntfy's own help.

### Direct (un-wrapped) entry

```yaml
- name: gh
  wrap: false
  description: GitHub CLI.
  install:
    command: pacman -S --noconfirm github-cli
    post_check: command -v gh
  config:
    path: .pi/gh-config.yaml
    format: yaml
    fields: {}
  commands:
    - name: pr
      description: Manage pull requests.
    - name: issue
      description: Manage issues.
```

`gh` does not need a wrapper because it has no per-workspace config
the agent should set automatically. The agent types `gh pr list` etc.
directly.

The committed catalog's `playwright-cli` entry is the standing example of
an un-wrapped entry: a pinned `npm install -g`, a global config file the
install command itself writes (chromium as the default browser), and the
usage lore kept in the web-fetch skill instead of a wrapper `--help`
banner (which only exists for wrapped entries).

## Caveats

* **Schema is hand-maintained.** Subcommand descriptions can drift from
  what the upstream tool actually does; verify against the upstream's
  help before relying on the snapshot.
* **No auto-upgrade detection.** Upstream upgrades don't trigger a
  re-install. Re-run `bash install.sh` after editing `install.command`
  (e.g. pinning a specific version). Note the asymmetry with `piext`: a
  pinned binary on PATH will not be replaced by an edited pin, because
  the `post_check` gate short-circuits the install. To force a pinned
  binary to move versions, remove the binary (and the global npm
  package) and re-run the install.
* **Wrapper flat-YAML only.** The wrapper reads `<key>: <value>` lines;
  complex YAML (lists, nested maps) is not supported for the
  per-workspace config file. Keep the schema flat.
* **`name` collision.** The entry name must match the basename of the
  installed binary — that's what install.sh uses to find it after
  install.
* **`NTFY_CONFIG` is a hard-coded convention** for now. If you wrap a
  CLI that uses a different env-var name for its native config file
  (e.g. `MY_CLI_CONFIG_FILE`), the wrapper will not pass the file
  through correctly. The clean fix would be a per-entry env-var
  override; this isn't exposed in the schema yet.
