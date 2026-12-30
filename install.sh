#!/usr/bin/env bash
set -euo pipefail

# install.sh — Sync this repo into the global install locations for the
# pi coding agent.
#
# Source layout (mirrors the deployed layout so relative paths in
# package.json work identically in source and production):
#
#   extensions/<name>/    ->  ~/.pi/agent/extensions/<name>/
#   skills/<name>/        ->  ~/.agents/skills/<name>/
#   lib/<name>/           ->  ~/.pi/agent/lib/<name>/     (shared libraries)
#   bin/                  ->  ~/.local/bin/                (PATH helpers)
#   defaults/             ->  ~/.pi/agent/<file>           (config files)
#   optin-catalog.json    ->  ~/.pi/agent/optin-catalog.json
#   pi-extensions.yaml    ->  installed via `piext install` (pi packages,
#                              version-pinned; deployed copy at
#                              ~/.pi/agent/pi-extensions.yaml)
#
# Opt-in is metadata, not filesystem layout. optin-catalog.json lists
# every opt-in item by name, with the extension and/or skill path it
# deploys to. Items NOT in the catalog are auto-loaded globally. The
# `optin` CLI (installed below) reads the catalog and writes to the
# project's .pi/settings.json.
#
# Install destinations:
#   skills/      -> ~/.agents/skills/
#   extensions/  -> ~/.pi/agent/extensions/  (npm install runs automatically)
#   lib/         -> ~/.pi/agent/lib/        (shared library code)
#   bin/         -> ~/.local/bin/
#   defaults/    -> ~/.pi/agent/             (one file per item; cmp -s to detect drift)
#   catalog      -> ~/.pi/agent/optin-catalog.json   (copied, not regenerated)
#
# Pi extensions from pi-extensions.yaml are pin-installed (best effort)
# via `my-extensions piext install`; external CLIs from external-clis.yaml
# are installed via `my-extensions external install`. Both catalogs are
# version-controlled in the repo root.
#
# Default behavior: skip a destination that already exists. This protects
# customised config files in ~/.pi/agent/ (e.g. a persona the user has
# actually written). Pass --update <category> to push new code or refreshed
# default config files when the destination already exists.

usage() {
  cat <<EOF
Usage: bash install.sh [OPTIONS]

Sync skills, extensions, shared libraries, default config files, and CLI
helpers from this repository to the pi coding agent's global install
locations, and configure exclusions for opt-in items.

DESTINATIONS
  skills/      -> ~/.agents/skills/
  extensions/  -> ~/.pi/agent/extensions/  (npm install runs automatically)
  lib/         -> ~/.pi/agent/lib/        (shared libraries)
  bin/         -> ~/.local/bin/
  defaults/    -> ~/.pi/agent/             (PERSONA.md, PROFILE.md, etc.)

By default, destinations that already exist are SKIPPED. This protects
customised config files (e.g. a persona you've actually written). Pass
--update to opt in to overwriting specific categories.

OPTIONS
  -n, --dry-run              Show what would change without writing anything
  -h, --help                 Show this help message
  -u, --update CATEGORY      Allow overwriting existing destinations in
                             CATEGORY. Repeatable. By default, existing
                             destinations are preserved.
  -c, --clean                Remove obsolete extensions (and prune stale
                             settings.json exclusions) so the install
                             matches the current source tree. Safe by
                             default: ~/.pi/agent/extensions/ is exclusive
                             to this repo. --clean-skills is a separate
                             opt-in for skills (see below).
  --clean-skills             Also remove skills on disk that are not in the
                             source tree. USE WITH CARE: ~/.agents/skills/
                             is the Agent Skills standard location and may
                             contain skills from other tools. By default,
                             --clean leaves foreign skills alone.

CATEGORIES (for --update)
  extensions                 ~/.pi/agent/extensions/*  (code, has npm deps)
  skills                     ~/.agents/skills/*        (prompt files)
  lib                        ~/.pi/agent/lib/*         (shared libraries)
  scripts                    ~/.local/bin/*            (bash helpers)
  defaults                   ~/.pi/agent/<file>        (config files in defaults/)
  all                        All of the above

EXAMPLES
  bash install.sh                                # Safe install: skip anything that exists
  bash install.sh --update extensions            # Also push new extension code
  bash install.sh --update defaults              # Also push refreshed default config files
                                                 # (e.g. an updated PROFILE.md)
  bash install.sh --update all                   # Push everything
  bash install.sh --update extensions --update scripts   # Compose
  bash install.sh --dry-run --update all         # Preview the destructive run
  bash install.sh --clean                        # After porting an extension
                                                 # away (e.g. genesis from
                                                 # TypeScript to Python):
                                                 # remove the obsolete code
                                                 # and prune stale
                                                 # settings.json exclusions.
  bash install.sh --clean --clean-skills         # Same as above, plus
                                                 # remove skills from
                                                 # ~/.agents/skills/ that
                                                 # are no longer in the
                                                 # source tree. Careful:
                                                 # this will delete skills
                                                 # from other repos too
                                                 # if their names overlap.
  bash install.sh --dry-run --clean --clean-skills  # Preview the cleanup
EOF
}

DRY_RUN=false
UPDATE_CATEGORIES=()
CLEAN_REQUESTED=false
CLEAN_SKILLS=false

while [[ $# -gt 0 ]]; do
  case "$1" in
    -u|--update)
      if [[ $# -lt 2 ]] || [[ "$2" == -* ]]; then
        echo "Error: --update requires a category (extensions, skills, lib, scripts, defaults, all)"
        usage
        exit 1
      fi
      case "$2" in
        extensions|skills|lib|scripts|defaults|all) UPDATE_CATEGORIES+=("$2") ;;
        *) echo "Unknown update category: $2"; usage; exit 1 ;;
      esac
      shift 2
      ;;
    -c|--clean) CLEAN_REQUESTED=true; shift ;;
    --clean-skills) CLEAN_SKILLS=true; shift ;;
    -n|--dry-run) DRY_RUN=true; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1"; usage; exit 1 ;;
  esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CATALOG_FILE="$SCRIPT_DIR/optin-catalog.json"

# ---------------------------------------------------------------------------
# should_update <category>
# ---------------------------------------------------------------------------
# Returns 0 (true) if the user passed --update for this category or for
# "all", 1 (false) otherwise. Categories not in the update set are
# skipped on disk, so customised config files are safe by default.
# ---------------------------------------------------------------------------

should_update() {
  local cat="$1"
  for c in "${UPDATE_CATEGORIES[@]}"; do
    if [[ "$c" == "all" || "$c" == "$cat" ]]; then
      return 0
    fi
  done
  return 1
}

# ---------------------------------------------------------------------------
# check_bundled_pi
# ---------------------------------------------------------------------------
# Warn when the active `pi` is a bundled SEA binary, which has a jiti
# resolver bug that breaks extensions using trailing-slash CJS requires.
#
# Background: pi's bundled Node distribution (the one mise installs) sets
# PI_BUNDLED_NODE=true, which forces jiti's tryNative=false. With tryNative
# off, jiti uses Node's ESM resolver to satisfy transitive CJS requires,
# and the ESM resolver rejects trailing-slash directory imports
# (`require("X/")`). Several CJS packages use that pattern — notably tr46
# (a jsdom dependency) does `require("punycode/")`. So jsdom-based
# extensions (e.g. web-fetch) fail to load with a cryptic
# `ResolveMessage: Cannot find module 'punycode/' from '...tr46/index.js'`
# error, and only under the bundled runtime.
#
# Fix: don't install pi via mise. Use `npm install -g
# @earendil-works/pi-coding-agent` (or pnpm/yarn global) instead. The
# source-dist version is not a SEA binary, so jiti uses CJS resolution
# and trailing-slash imports just work.
#
# We warn but don't fail — some extensions are unaffected, and the user
# might be intentionally using the bundled binary.
# ---------------------------------------------------------------------------

check_bundled_pi() {
  local pi_path
  pi_path="$(command -v pi 2>/dev/null || true)"
  [[ -z "$pi_path" ]] && return 0

  # Path-based: mise installs under ~/.local/share/mise/installs/pi/*/pi/pi
  if [[ "$pi_path" == */.local/share/mise/installs/pi/* ]]; then
    echo "WARNING: bundled pi detected at $pi_path" >&2
    echo "  Extensions whose transitive deps use require(\"X/\") (e.g. web-fetch via tr46)" >&2
    echo "  will fail to load with: ResolveMessage: Cannot find module 'punycode/' from '...tr46/index.js'" >&2
    echo "  Fix: rm -rf ~/.local/share/mise/installs/pi && npm install -g @earendil-works/pi-coding-agent" >&2
    return 1
  fi

  # File-type-based: bundled is a ~100MB ELF; source-dist is a small JS file
  if file "$pi_path" 2>/dev/null | grep -q "ELF"; then
    echo "WARNING: bundled pi binary detected at $pi_path" >&2
    echo "  This is a SEA (Single Executable Application) binary that forces" >&2
    echo "  tryNative=false on jiti, breaking trailing-slash CJS requires." >&2
    echo "  Fix: npm install -g @earendil-works/pi-coding-agent" >&2
    return 1
  fi

  return 0
}

# ---------------------------------------------------------------------------
# Host dependency check
# ---------------------------------------------------------------------------
# Verifies that the binaries this repo's extensions rely on are on PATH.
# Does NOT fail if anything is missing — the install proceeds regardless.
# The user (host owner) gets a clear picture of what's available so they can
# install anything that's needed before invoking the affected tools.
# ---------------------------------------------------------------------------

# Color codes only when stdout is a TTY (so piped/redirected output is clean).
if [[ -t 1 ]]; then
  GREEN='\033[32m'
  YELLOW='\033[33m'
  RESET='\033[0m'
else
  GREEN=''
  YELLOW=''
  RESET=''
fi

# Check a single dependency. Prints one line; returns 0 if found, 1 if not.
check_dep() {
  local name="$1"
  local hint="$2"
  if command -v "$name" >/dev/null 2>&1; then
    # Capture the first line of `<name> --version` for context.
    local version
    version=$("$name" --version 2>&1 | head -n1)
    if [[ -n "$version" ]]; then
      printf "  ${GREEN}\xe2\x9c\x93${RESET} %-8s %s\n" "$name" "$version"
    else
      printf "  ${GREEN}\xe2\x9c\x93${RESET} %-8s (found)\n" "$name"
    fi
    return 0
  else
    printf "  ${YELLOW}\xe2\x9a\xa0${RESET} %-8s NOT FOUND\n" "$name"
    if [[ -n "$hint" ]]; then
      printf "                 %s\n" "$hint"
    fi
    return 1
  fi
}

check_dependencies() {
  echo "Host dependencies:"
  # `|| true` so a missing dep doesn't kill the script under `set -e`. We
  # intentionally collect all three results, then continue regardless.
  check_dep "node" "Required to run extensions. Install from https://nodejs.org/ or your package manager." || true
  check_dep "npm"  "Required to install extension deps. Usually bundled with Node.js." || true
  check_dep "uv"   "Required for the my-extensions Python package (uv tool install -e .). Install: https://docs.astral.sh/uv/" || true
  check_dep "uvx"  "Required by the markitdown extension. Bundled with uv." || true
  echo ""

  # Bundled-pi guard. Warn but don't exit; the install can still succeed,
  # the broken extensions just won't work until pi is replaced.
  check_bundled_pi || true
  echo ""
}

# ---------------------------------------------------------------------------
# install_items <src_dir> <dest_dir> <category> <kind_label>
# ---------------------------------------------------------------------------
# Generic copy-loop. For each subdirectory of src_dir, copies its contents
# into dest_dir/<subdir_name>. Runs `npm install` and Playwright browser
# install if package.json declares those deps.
# ---------------------------------------------------------------------------

install_items() {
  local src_dir="$1"
  local dest_dir="$2"
  local category="$3"
  local kind_label="$4"

  if [[ ! -d "$src_dir" ]]; then
    return
  fi

  local overwrite="false"
  if should_update "$category"; then
    overwrite="true"
  fi

  echo "Installing $kind_label to $dest_dir ..."
  mkdir -p "$dest_dir"

  for item_path in "$src_dir"/*/; do
    if [[ ! -d "$item_path" ]]; then
      continue
    fi

    local item_name="$(basename "$item_path")"
    local item_dest="$dest_dir/$item_name"

    if [[ -d "$item_dest" ]]; then
      if [[ "$overwrite" == "true" ]]; then
        echo "  Overwriting $item_name..."
        [[ "$DRY_RUN" == false ]] && cp -r "$item_path"/* "$item_dest/"
      else
        echo "  Skipping $item_name (already installed, use --update $category to overwrite)"
      fi
    else
      echo "  Installing $item_name..."
      [[ "$DRY_RUN" == false ]] && mkdir -p "$item_dest" && cp -r "$item_path"/* "$item_dest/"
    fi

    # Post-install: run npm install if package.json exists
    if [[ -f "$item_dest/package.json" && "$DRY_RUN" == false ]]; then
      echo "  Running npm install for $item_name..."
      (cd "$item_dest" && npm install 2>&1 || echo "    npm install failed, continuing...")

      # Check if playwright is in dependencies and install browser
      if grep -q '"playwright"' "$item_dest/package.json" 2>/dev/null; then
        echo "  Installing Playwright browsers for $item_name..."
        (cd "$item_dest" && npx playwright install chromium 2>&1 || echo "    Playwright install failed, continuing...")
      fi
    fi
  done

  echo "Done."
}

# ---------------------------------------------------------------------------
# Drift detection (filesystem vs optin-catalog.json)
# ---------------------------------------------------------------------------
# After all installs, compare the deployed catalog to what's on disk in
# extensions/ and skills/. Print warnings (don't fail) for:
#   - Items on disk but not in catalog: will be deployed as global
#   - Items in catalog but not on disk: will be skipped silently
# ---------------------------------------------------------------------------

warn_drift() {
  # Collect the set of on-disk directory names that the catalog
  # references via its extension/skill paths. An entry's `name` is
  # only the display label — what matters for "is this deployed?" is
  # whether the extension or skill path resolves to a real directory.
  local -a catalog_basenames=()
  if [[ -f "$CATALOG_FILE" ]]; then
    while IFS= read -r n; do
      [[ -n "$n" ]] && catalog_basenames+=("$n")
    done < <(CATALOG="$CATALOG_FILE" node -e '
      const fs = require("fs");
      const cat = JSON.parse(fs.readFileSync(process.env.CATALOG, "utf8"));
      const seen = new Set();
      for (const e of cat) {
        if (e.extension) {
          const m = e.extension.match(/\/([^\/]+)\/?$/);
          if (m) seen.add(m[1]);
        }
        if (e.skill) {
          const m = e.skill.match(/\/([^\/]+)\/?$/);
          if (m) seen.add(m[1]);
        }
      }
      for (const n of seen) console.log(n);
    ')
  fi

  in_catalog() {
    local name="$1"
    for n in "${catalog_basenames[@]}"; do
      [[ "$n" == "$name" ]] && return 0
    done
    return 1
  }

  # Items on disk but not in catalog.
  local -a filesystem_only=()
  for d in "$SCRIPT_DIR/extensions"/*/; do
    [[ -d "$d" ]] || continue
    local ext_name="$(basename "$d")"
    if ! in_catalog "$ext_name"; then
      filesystem_only+=("extension: $ext_name")
    fi
  done
  for d in "$SCRIPT_DIR/skills"/*/; do
    [[ -d "$d" ]] || continue
    local skill_name="$(basename "$d")"
    if ! in_catalog "$skill_name"; then
      filesystem_only+=("skill: $skill_name")
    fi
  done

  # Items in catalog but not on disk (any referenced path missing).
  local -a catalog_only=()
  if [[ -f "$CATALOG_FILE" ]]; then
    while IFS= read -r n; do
      [[ -n "$n" ]] && catalog_only+=("$n")
    done < <(
      CATALOG="$CATALOG_FILE" REPO="$SCRIPT_DIR" node -e '
        const fs = require("fs");
        const path = require("path");
        const repo = process.env.REPO || ".";
        const cat = JSON.parse(fs.readFileSync(process.env.CATALOG, "utf8"));
        for (const e of cat) {
          const missing = [];
          if (e.extension) {
            const m = e.extension.match(/\/([^\/]+)\/?$/);
            if (m && !fs.existsSync(path.join(repo, "extensions", m[1]))) missing.push("ext");
          }
          if (e.skill) {
            const m = e.skill.match(/\/([^\/]+)\/?$/);
            if (m && !fs.existsSync(path.join(repo, "skills", m[1]))) missing.push("skill");
          }
          if (missing.length > 0) {
            console.log(e.name + " [missing: " + missing.join(", ") + "]");
          }
        }
      '
    )
  fi

  if [[ ${#filesystem_only[@]} -gt 0 ]]; then
    echo ""
    echo "WARN: items on disk but not in optin-catalog.json (will be deployed as global):"
    for x in "${filesystem_only[@]}"; do
      echo "  - $x"
    done
    echo "  Add them to optin-catalog.json to make them opt-in."
  fi

  if [[ ${#catalog_only[@]} -gt 0 ]]; then
    echo ""
    echo "WARN: items in optin-catalog.json but not on disk (will be skipped):"
    for x in "${catalog_only[@]}"; do
      echo "  - $x"
    done
    echo "  Restore the source or remove them from optin-catalog.json."
  fi
}

# ---------------------------------------------------------------------------
# Default exclusions for opt-in items
# ---------------------------------------------------------------------------
# Every entry in optin-catalog.json that has an extension or skill path
# gets an exclusion entry in ~/.pi/agent/settings.json so unrelated pi
# sessions stay light. We skip items the user has already configured
# (inclusion, exclusion, or removal). Idempotent and respectful of
# existing user choices.
#
# To enable an opt-in item:
#   - One-off (session):  pi -e ~/.pi/agent/extensions/<name>
#                         pi --skill ~/.agents/skills/<name>
#   - Per-project:        use the `optin` command (installed below)
#   - Globally:           `pi config`  (toggle the exclusion off)
# ---------------------------------------------------------------------------

ensure_optin_excluded() {
  local real_settings="$HOME/.pi/agent/settings.json"
  local settings="$real_settings"
  local dry_run_settings="/tmp/install-dryrun-settings.json"

  if [[ "$DRY_RUN" == true ]]; then
    settings="$dry_run_settings"
    # In dry-run we write to a temp file to leave the real settings
    # untouched. But we still want the dry-run to be faithful, so seed
    # the temp file from the real settings.json if it exists. Without
    # this, ensure_optin_excluded starts with `{}` and prune_settings
    # downstream sees no entries to remove even though the real file
    # has seven stale exclusions on a fresh install.
    if [[ -f "$real_settings" ]]; then
      mkdir -p "$(dirname "$dry_run_settings")"
      cp "$real_settings" "$dry_run_settings"
    fi
  fi

  if [[ ! -f "$CATALOG_FILE" ]]; then
    return
  fi

  mkdir -p "$(dirname "$settings")"
  [[ ! -f "$settings" ]] && echo '{}' > "$settings"

  SETTINGS_FILE="$settings" \
  CATALOG="$CATALOG_FILE" \
  node -e '
    const fs = require("fs");
    const file = process.env.SETTINGS_FILE;
    const cat = JSON.parse(fs.readFileSync(process.env.CATALOG, "utf8"));

    let cfg = {};
    try { cfg = JSON.parse(fs.readFileSync(file, "utf8")); }
    catch (e) { cfg = {}; }

    // Build a quick lookup of existing user entries per item. We treat any
    // string referring to the item as "user already configured it" and
    // skip; we only add an exclusion if neither an inclusion nor exclusion
    // is present. This preserves user choices both ways.
    //
    // Note: the substring check below MUST use word boundaries. The naive
    // `e.includes(item)` would match a short name (e.g. "agent") against
    // a longer existing entry (e.g. "-extensions/agent-workspace/index.ts")
    // and skip adding the exclusion. We use a regex that requires the item
    // name to be preceded by "/" or "+/" and followed by "/" or end-of-string.
    const hasUserEntry = (arr, item) => {
      const re = new RegExp(`[+/]${item.replace(/[.*+?^${}()|[\\]\\\\]/g, "\\\\$&")}(?:/|$)`);
      return Array.isArray(arr) && arr.some((e) => typeof e === "string" && re.test(e));
    };

    const extExclusion = (name) => `-extensions/${name}/index.ts`;
    const skillExclusion = (name) => `-skills/${name}`;

    let addedExt = 0, skippedExt = 0, addedSkill = 0, skippedSkill = 0;

    cfg.extensions = Array.isArray(cfg.extensions) ? cfg.extensions : [];
    cfg.skills = Array.isArray(cfg.skills) ? cfg.skills : [];

    for (const entry of cat) {
      if (entry.extension) {
        // Derive extension name from the path for the exclusion lookup.
        const m = entry.extension.match(/extensions\/([^/]+)\/?$/);
        const name = m ? m[1] : entry.name;
        if (hasUserEntry(cfg.extensions, name)) {
          skippedExt++;
        } else {
          cfg.extensions.push(extExclusion(name));
          addedExt++;
        }
      }
      if (entry.skill) {
        const m = entry.skill.match(/skills\/([^/]+)\/?$/);
        const name = m ? m[1] : entry.name;
        if (hasUserEntry(cfg.skills, name)) {
          skippedSkill++;
        } else {
          cfg.skills.push(skillExclusion(name));
          addedSkill++;
        }
      }
    }

    fs.writeFileSync(file, JSON.stringify(cfg, null, 2) + "\n");

    const parts = [];
    if (addedExt > 0)    parts.push(`added ${addedExt} extension exclusion(s)`);
    if (skippedExt > 0)  parts.push(`${skippedExt} extension(s) already configured by user`);
    if (addedSkill > 0)  parts.push(`added ${addedSkill} skill exclusion(s)`);
    if (skippedSkill >0) parts.push(`${skippedSkill} skill(s) already configured by user`);
    if (parts.length > 0) {
      console.log(`Updated ${file}:`);
      for (const p of parts) console.log("  - " + p);
      console.log("  (Use \"+\" entries or remove the line to enable an opt-in item.)");
    } else {
      console.log(`${file} already covers all opt-in items; no changes.`);
    }
  '
}

# ===========================================================================
# --clean: prune obsolete extensions, skills, and settings exclusions
# ===========================================================================
# Without --clean, install.sh is additive — it copies fresh content and
# optionally overwrites existing ones, but never removes anything that
# has been deleted from the source tree. That's the right default for a
# day-to-day install (the user might have other reasons to keep a
# stray file lying around).
#
# After ports that delete an extension or relocate a skill (e.g. the
# move of arxiv/gmail/markitdown/memory/youtube-transcript from
# TypeScript extensions into Python subpackages), that additive
# behavior leaves orphaned directories and stale settings.json
# exclusion entries behind. --clean reconciles the install to match
# the current source tree:
#
#   1. Remove ~/.pi/agent/extensions/<name>/ directories whose names
#      are no longer in the repo's extensions/ tree. ALWAYS done
#      when --clean is set; ~/.pi/agent/extensions/ is exclusive to
#      this repo so this is safe.
#   2. Remove ~/.agents/skills/<name>/ directories whose names are
#      no longer in the repo's skills/ tree. ONLY done when
#      --clean-skills is set in addition; ~/.agents/skills/ is the
#      shared Agent Skills standard location and may hold skills
#      from other tools, so this is opt-in and destructive.
#   3. Prune settings.json entries (-extensions/<name>/index.ts and
#      -skills/<name>) whose corresponding directory is gone.
#
# Loose files (e.g. omarchy-system-theme.ts) are not touched.
# defaults/ and bin/ are not touched (they're user-data, not
# managed by this repo's directory layout).
#
# Always respects --dry-run.
# ---------------------------------------------------------------------------

# list_dir_names <dir>
# Emits the names of subdirectories in <dir>, one per line, sorted.
# Skips files and symlinks to files — we only operate on directories
# because extensions and skills are always directories.
list_dir_names() {
  local dir="$1"
  if [[ ! -d "$dir" ]]; then
    return
  fi
  # -1 ensures one-per-line even with weird names; -- resolves the
  # symlink before testing; skip dotfiles / OS garbage.
  for entry in "$dir"/*; do
    [[ -L "$entry" ]] && entry="$(readlink -f "$entry")"
    if [[ -d "$entry" ]]; then
      basename "$entry"
    fi
  done | LC_ALL=C sort
}

# remove_dir <path> <label>
# Soft wrapper around rm -rf that gates on DRY_RUN.
remove_dir() {
  local path="$1"
  local label="$2"
  if [[ "$DRY_RUN" == true ]]; then
    echo "  (dry-run) would remove $label: $path"
  else
    echo "  removing $label: $path"
    rm -rf "$path"
  fi
}

# prune_dirs_to_match <src_dir> <dest_dir> <label>
# Removes subdirectories of <dest_dir> whose names aren't in <src_dir>.
prune_dirs_to_match() {
  local src_dir="$1"
  local dest_dir="$2"
  local label="$3"
  local removed_names_var="$4"  # name of array var to populate with removed names (for cross-step virtual state)

  if [[ ! -d "$dest_dir" ]]; then
    return
  fi

  # Build a set of names that exist in the source tree.
  local -a expected=()
  if [[ -d "$src_dir" ]]; then
    while IFS= read -r n; do
      [[ -n "$n" ]] && expected+=("$n")
    done < <(list_dir_names "$src_dir")
  fi

  local removed=0
  local skipped=0
  local removed_names=()
  while IFS= read -r name; do
    [[ -z "$name" ]] && continue
    local in_expected="false"
    for e in "${expected[@]}"; do
      if [[ "$e" == "$name" ]]; then
        in_expected="true"
        break
      fi
    done

    if [[ "$in_expected" == "true" ]]; then
      skipped=$((skipped + 1))
    else
      remove_dir "$dest_dir/$name" "$label/$name"
      removed_names+=("$name")
      removed=$((removed + 1))
    fi
  done < <(list_dir_names "$dest_dir")

  # Hand the removed-names list back to the caller via the named variable.
  # In dry-run, the dirs were never actually removed, so the caller can
  # use this list to virtualize the post-cleanup disk state when
  # computing stale settings exclusions.
  if [[ -n "$removed_names_var" ]]; then
    eval "$removed_names_var=()"
    for n in "${removed_names[@]}"; do
      eval "$removed_names_var+=(\"\$n\")"
    done
  fi

  if [[ $removed -gt 0 || $skipped -gt 0 ]]; then
    echo "  $label: $removed removed, $skipped kept (in repo)"
  fi
}

prune_orphaned_extensions() {
  echo "Pruning extensions not in source tree..."
  prune_dirs_to_match \
    "$SCRIPT_DIR/extensions" \
    "$HOME/.pi/agent/extensions" \
    "extension" \
    PRUNED_EXT_NAMES
}

prune_orphaned_skills() {
  echo "Pruning skills not in source tree..."
  # PRUNED_SKILL_NAMES is populated so prune_settings_exclusions can
  # virtualize the post-cleanup disk state in dry-run.
  if [[ -n "${PRUNED_SKILL_NAMES+x}" ]]; then
    :
  else
    declare -g PRUNED_SKILL_NAMES=()
  fi
  prune_dirs_to_match \
    "$SCRIPT_DIR/skills" \
    "$HOME/.agents/skills" \
    "skill" \
    PRUNED_SKILL_NAMES
}

# prune_settings_exclusions
# Strips -extensions/<name>/index.ts and -skills/<name> entries from
# ~/.pi/agent/settings.json whose <name> directory is gone from the
# post-install disk state (i.e. both the source tree and the deployed
# directory agree it's obsolete).
prune_settings_exclusions() {
  local settings="$HOME/.pi/agent/settings.json"
  if [[ "$DRY_RUN" == true ]]; then
    settings="/tmp/install-dryrun-settings.json"
  fi
  if [[ ! -f "$settings" ]]; then
    return
  fi

  # Build sets: extensions present in the source tree (won't be pruned),
  # and currently deployed extension names on disk. We subtract the
  # would-be-pruned sets from the disk sets so dry-run is faithful
  # (otherwise the dry-run would miss entries whose backing directory
  # would be removed if we ran for real).
  in_list() {
    local needle="$1"
    shift
    for item in "$@"; do
      [[ "$item" == "$needle" ]] && return 0
    done
    return 1
  }

  local -a src_ext_names=()
  if [[ -d "$SCRIPT_DIR/extensions" ]]; then
    while IFS= read -r n; do
      [[ -n "$n" ]] && src_ext_names+=("$n")
    done < <(list_dir_names "$SCRIPT_DIR/extensions")
  fi
  local -a disk_ext_names=()
  if [[ -d "$HOME/.pi/agent/extensions" ]]; then
    while IFS= read -r n; do
      [[ -n "$n" ]] && disk_ext_names+=("$n")
    done < <(list_dir_names "$HOME/.pi/agent/extensions")
  fi
  # Subtract would-be-pruned extensions so dry-run matches a real run.
  if [[ "${#PRUNED_EXT_NAMES[@]}" -gt 0 ]]; then
    local -a disk_ext_filtered=()
    for n in "${disk_ext_names[@]}"; do
      if ! in_list "$n" "${PRUNED_EXT_NAMES[@]}"; then
        disk_ext_filtered+=("$n")
      fi
    done
    disk_ext_names=("${disk_ext_filtered[@]}")
  fi

  local -a src_skill_names=()
  if [[ -d "$SCRIPT_DIR/skills" ]]; then
    while IFS= read -r n; do
      [[ -n "$n" ]] && src_skill_names+=("$n")
    done < <(list_dir_names "$SCRIPT_DIR/skills")
  fi
  local -a disk_skill_names=()
  if [[ -d "$HOME/.agents/skills" ]]; then
    while IFS= read -r n; do
      [[ -n "$n" ]] && disk_skill_names+=("$n")
    done < <(list_dir_names "$HOME/.agents/skills")
  fi
  if [[ "${#PRUNED_SKILL_NAMES[@]}" -gt 0 ]]; then
    local -a disk_skill_filtered=()
    for n in "${disk_skill_names[@]}"; do
      if ! in_list "$n" "${PRUNED_SKILL_NAMES[@]}"; then
        disk_skill_filtered+=("$n")
      fi
    done
    disk_skill_names=("${disk_skill_filtered[@]}")
  fi

  if [[ "$DRY_RUN" == true ]]; then
    echo "Pruning stale -extensions/<name> and -skills/<name> entries from $settings..."
  else
    echo "Pruning stale settings.json exclusion entries..."
  fi

  # SETTINGS_FILE is the real path on real runs, /tmp on dry-run so
  # we don't rewrite the user's settings during preview.
  local write_target="$settings"

  SETTINGS_FILE="$write_target" \
  SRC_EXT_JSON="$(printf '%s\n' "${src_ext_names[@]}" | jq -R . | jq -cs .)" \
  DISK_EXT_JSON="$(printf '%s\n' "${disk_ext_names[@]}" | jq -R . | jq -cs .)" \
  SRC_SKILL_JSON="$(printf '%s\n' "${src_skill_names[@]}" | jq -R . | jq -cs .)" \
  DISK_SKILL_JSON="$(printf '%s\n' "${disk_skill_names[@]}" | jq -R . | jq -cs .)" \
  DRY_RUN_FLAG="$DRY_RUN" \
  node -e '
    const fs = require("fs");
    const file = process.env.SETTINGS_FILE;
    const srcExt = JSON.parse(process.env.SRC_EXT_JSON);
    const diskExt = JSON.parse(process.env.DISK_EXT_JSON);
    const srcSkill = JSON.parse(process.env.SRC_SKILL_JSON);
    const diskSkill = JSON.parse(process.env.DISK_SKILL_JSON);
    const dryRun = process.env.DRY_RUN_FLAG === "true";

    const srcExtSet = new Set(srcExt);
    const diskExtSet = new Set(diskExt);
    const srcSkillSet = new Set(srcSkill);
    const diskSkillSet = new Set(diskSkill);

    let cfg = {};
    try { cfg = JSON.parse(fs.readFileSync(file, "utf8")); }
    catch (e) { cfg = {}; }

    // A exclusion is stale iff the referenced directory is missing
    // from both the source tree and the post-cleanup disk. Entries
    // pointing at an existing directory are user choices we respect.
    const extExcl = /^-?extensions\/([^\/]+)\/index\.ts$/;
    const skillExcl = /^-?skills\/([^\/]+)$/;
    let extRemoved = 0, skillRemoved = 0;

    // An exclusion is stale iff the referenced directory is missing
    // from both the source tree and the post-cleanup disk. We respect
    // user choices pointing at directories that exist on disk or in
    // source — even if the entry does not match the current catalog
    // shape (e.g. + or - entries).
    function isStale(name, srcSet, diskSet) {
      return !srcSet.has(name) && !diskSet.has(name);
    }

    if (Array.isArray(cfg.extensions)) {
      const kept = [];
      for (const entry of cfg.extensions) {
        if (typeof entry !== "string") { kept.push(entry); continue; }
        const m = entry.match(extExcl);
        if (!m) { kept.push(entry); continue; }
        if (isStale(m[1], srcExtSet, diskExtSet)) {
          extRemoved++;
          if (!dryRun) continue;
          kept.push(entry);
        } else {
          kept.push(entry);
        }
      }
      cfg.extensions = kept;
    }
    if (Array.isArray(cfg.skills)) {
      const kept = [];
      for (const entry of cfg.skills) {
        if (typeof entry !== "string") { kept.push(entry); continue; }
        const m = entry.match(skillExcl);
        if (!m) { kept.push(entry); continue; }
        if (isStale(m[1], srcSkillSet, diskSkillSet)) {
          skillRemoved++;
          if (!dryRun) continue;
          kept.push(entry);
        } else {
          kept.push(entry);
        }
      }
      cfg.skills = kept;
    }

    if (dryRun) {
      if (extRemoved > 0 || skillRemoved > 0) {
        console.log(`  (dry-run) would remove ${extRemoved} extension exclusion(s) and ${skillRemoved} skill exclusion(s) from ${file}`);
      } else {
        console.log(`  (dry-run) no stale entries in ${file}`);
      }
    } else {
      fs.writeFileSync(file, JSON.stringify(cfg, null, 2) + "\n");
      if (extRemoved > 0 || skillRemoved > 0) {
        console.log(`  removed ${extRemoved} extension exclusion(s) and ${skillRemoved} skill exclusion(s) from ${file}`);
      } else {
        console.log("  no stale exclusion entries in $settings to remove");
      }
    }
  '
}

# ---------------------------------------------------------------------------
# Opt-in catalog (copy, don't generate)
# ---------------------------------------------------------------------------
# The catalog is the source of truth for opt-in items. It's committed
# to git so it has version control history. We just copy it to
# ~/.pi/agent/optin-catalog.json — no regeneration, no parsing of
# package.json or SKILL.md files.
# ---------------------------------------------------------------------------

copy_optin_catalog() {
  if [[ ! -f "$CATALOG_FILE" ]]; then
    return
  fi

  local catalog_dest="$HOME/.pi/agent/optin-catalog.json"
  [[ "$DRY_RUN" == true ]] && catalog_dest="/tmp/install-dryrun-optin-catalog.json"

  mkdir -p "$(dirname "$catalog_dest")"

  if [[ "$DRY_RUN" == true ]]; then
    echo "Would copy optin-catalog.json -> $catalog_dest"
  else
    cp "$CATALOG_FILE" "$catalog_dest"
    echo "Wrote opt-in catalog: $catalog_dest"
  fi
}

# ---------------------------------------------------------------------------
# Helper scripts on PATH
# ---------------------------------------------------------------------------
# Bash scripts under bin/ are copied into ~/.local/bin/ so they're on PATH
# for interactive shells and for invocation from within a pi session.
# Currently:
#   - optin              multi-select picker for opt-in items
#   - agent-workspace    multi-agent pi workspaces backed by tmux
#
# Anything you drop in bin/ gets picked up automatically on the next
# install.sh run.
# ---------------------------------------------------------------------------

install_scripts() {
  local src dest name
  local overwrite="false"
  if should_update "scripts"; then
    overwrite="true"
  fi

  if [[ ! -d "$SCRIPT_DIR/bin" ]]; then
    return
  fi

  for src in "$SCRIPT_DIR"/bin/*; do
    if [[ ! -f "$src" ]]; then
      continue
    fi
    name="$(basename "$src")"
    dest="$HOME/.local/bin/$name"

    mkdir -p "$(dirname "$dest")"

    if [[ -f "$dest" ]]; then
      if [[ "$overwrite" == "true" ]]; then
        echo "Overwriting $name at $dest..."
        if [[ "$DRY_RUN" == true ]]; then
          echo "  (dry-run: would copy $src -> $dest and chmod +x)"
        else
          cp "$src" "$dest"
          chmod +x "$dest"
        fi
      elif cmp -s "$src" "$dest"; then
        echo "$name already up to date at $dest"
        continue
      else
        echo "$name at $dest differs from source; re-run with --update scripts to overwrite."
        continue
      fi
    else
      echo "Installing $name to $dest ..."
      if [[ "$DRY_RUN" == true ]]; then
        echo "  (dry-run: would copy $src -> $dest and chmod +x)"
      else
        cp "$src" "$dest"
        chmod +x "$dest"
      fi
    fi
  done
}

# ---------------------------------------------------------------------------
# Default artefacts
# ---------------------------------------------------------------------------
# Files under defaults/ are dropped into ~/.pi/agent/ — the persona
# extension's global scope — so a fresh install ships with a working
# default persona out of the box.
#
# By default, existing files are preserved (so a personalised PERSONA.md
# the user has actually written is safe). Pass --update defaults to push
# a refreshed default. --update all does the same.
# ---------------------------------------------------------------------------

install_defaults() {
  local src_dir="$SCRIPT_DIR/defaults"

  if [[ ! -d "$src_dir" ]]; then
    return
  fi

  # Dry-run still uses the real destination, so the cmp -s check below
  # reflects what would actually happen. The actual copy is gated by
  # DRY_RUN, so no files are written during a dry run.
  local dest_dir="$HOME/.pi/agent"
  local overwrite="false"
  if should_update "defaults"; then
    overwrite="true"
  fi

  mkdir -p "$dest_dir"

  for src in "$src_dir"/*; do
    [[ -f "$src" ]] || continue
    local name="$(basename "$src")"
    local dest="$dest_dir/$name"

    if [[ -f "$dest" ]]; then
      if [[ "$overwrite" == "true" ]]; then
        echo "Overwriting $name at $dest..."
        [[ "$DRY_RUN" == false ]] && cp "$src" "$dest"
      elif cmp -s "$src" "$dest"; then
        echo "$name already up to date at $dest"
        continue
      else
        echo "$name at $dest differs from defaults; re-run with --update defaults to overwrite."
        continue
      fi
    else
      echo "Installing $name to $dest ..."
      [[ "$DRY_RUN" == false ]] && cp "$src" "$dest"
    fi
  done
}

# ===========================================================================
# Python package install (uv tool install -e .)
# ===========================================================================
# If the repo has a pyproject.toml at its root with a [project.scripts]
# section (i.e. it's a uv-installable Python package), sync the editable
# install so the bin scripts end up on PATH and the package is importable
# from any Python. uv is idempotent and a no-op when nothing has changed.
# ---------------------------------------------------------------------------

install_python_package() {
  if [[ ! -f "$SCRIPT_DIR/pyproject.toml" ]]; then
    return
  fi
  if ! command -v uv >/dev/null 2>&1; then
    echo "Skipping my-extensions Python install: 'uv' not on PATH."
    echo "  Install uv (https://docs.astral.sh/uv/) and re-run install.sh."
    return
  fi
  if ! grep -q '\[project\.scripts\]' "$SCRIPT_DIR/pyproject.toml" 2>/dev/null; then
    return
  fi

  if [[ "$DRY_RUN" == true ]]; then
    echo "Would run: uv tool install -e $SCRIPT_DIR (idempotent)"
    return
  fi

  echo "Installing my-extensions Python package (uv tool install -e .)..."
  (cd "$SCRIPT_DIR" && uv tool install -e . 2>&1) || echo "    uv tool install failed; continuing."
}

# ---------------------------------------------------------------------------
# External CLIs (declarative catalog)
# ---------------------------------------------------------------------------
# The repo root has an ``external-clis.yaml`` committed catalog. Each
# entry carries an install command + post-check + (optionally) a
# `wrap: true` flag and a per-workspace config schema. ``bash
# install.sh`` runs every entry's install.command (idempotent; gated
# by post_check), generates ``my-<name>`` wrappers for wrapped
# entries, and copies the catalog to ``~/.pi/agent/external-clis.yaml``
# so the runtime ``my-extensions info`` snapshot picks it up.
#
# The actual install + wrapper generation lives in the Python
# subpackage (``my-extensions external install``) so all catalog
# logic is in one place. install.sh is just the thin orchestrator.
# ---------------------------------------------------------------------------

install_external_clis() {
  local catalog_src="$SCRIPT_DIR/external-clis.yaml"

  if [[ ! -f "$catalog_src" ]]; then
    return
  fi

  echo "Installing external CLIs from external-clis.yaml ..."

  if [[ "$DRY_RUN" == true ]]; then
    echo "(dry-run: would run 'my-extensions external install --catalog $catalog_src')"
    return
  fi

  if ! command -v my-extensions >/dev/null 2>&1; then
    echo "  Skipping: 'my-extensions' not on PATH. Did 'uv tool install -e .' succeed above?"
    return
  fi

  my-extensions external install --catalog "$catalog_src" || echo "    external install reported issues; check output above."
}

# ---------------------------------------------------------------------------
# Pi extensions (version-pinned packages from pi-extensions.yaml)
# ---------------------------------------------------------------------------
# The repo root has a ``pi-extensions.yaml`` catalog declaring the pi
# packages (npm or git) this repo wants on every machine, each with a
# hard version pin enforced by the loader (npm: exact semver; git:
# explicit ref). The install is best effort: one failing entry is
# reported and the rest continue, so a flaky registry on a fresh
# machine never blocks the rest of the install. The deployed catalog
# copy lands at ``~/.pi/agent/pi-extensions.yaml`` so runtime reads
# (``my-extensions piext list``) see it.
#
# The actual install lives in the Python subpackage (``piext install``);
# install.sh is the thin orchestrator, same as install_external_clis.
# ---------------------------------------------------------------------------

install_pi_extensions() {
  local catalog_src="$SCRIPT_DIR/pi-extensions.yaml"

  if [[ ! -f "$catalog_src" ]]; then
    return
  fi

  echo "Installing pinned pi extensions from pi-extensions.yaml ..."

  if [[ "$DRY_RUN" == true ]]; then
    echo "(dry-run: would run 'my-extensions piext install --catalog $catalog_src')"
    return
  fi

  if ! command -v piext >/dev/null 2>&1; then
    echo "  Skipping: 'piext' not on PATH. Did 'uv tool install -e .' succeed above?"
    return
  fi

  piext install --catalog "$catalog_src" || echo "    piext install reported issues; check output above."
}

# ===========================================================================
# Run
# ===========================================================================

check_dependencies

# Skills → ~/.agents/skills/
install_items "$SCRIPT_DIR/skills" "$HOME/.agents/skills" "skills" "skills"

# Extensions → ~/.pi/agent/extensions/
install_items "$SCRIPT_DIR/extensions" "$HOME/.pi/agent/extensions" "extensions" "extensions"

# Shared libraries → ~/.pi/agent/lib/
# Deployed alongside extensions so file: deps in extension package.json
# resolve correctly in the production layout (the source and deployed
# layouts mirror each other so the relative paths are the same).
install_items "$SCRIPT_DIR/lib" "$HOME/.pi/agent/lib" "lib" "shared libraries"

# Drift warnings — disk vs catalog
warn_drift

# Default exclusions for opt-in items
ensure_optin_excluded

# --clean: prune orphaned extensions/skills and stale settings entries.
# Order matters:
#   1. prune extensions on disk first (~/.pi/agent/extensions/ is
#      exclusive to this repo, so this is always safe)
#   2. ensure_optin_excluded has already added catalog-driven exclusions
#   3. prune_settings_exclusions drops entries whose target is gone
#   4. (only if --clean-skills) prune skills -- dangerous because
#      ~/.agents/skills/ is the shared Agent Skills location
if [[ "$CLEAN_REQUESTED" == true ]]; then
  echo ""
  echo "=== --clean: reconciling install to match source tree ==="
  # These two arrays are populated by prune_dirs_to_match so
  # prune_settings_exclusions can virtualize the post-cleanup disk
  # state for an accurate dry-run. Initialize them empty.
  declare -g PRUNED_EXT_NAMES=()
  declare -g PRUNED_SKILL_NAMES=()

  prune_orphaned_extensions
  prune_settings_exclusions
  if [[ "$CLEAN_SKILLS" == true ]]; then
    echo "(--clean-skills was set: also pruning orphaned skills)"
    prune_orphaned_skills
  else
    echo "(skipping skill cleanup; pass --clean-skills to also remove orphaned"
    echo " skills from ~/.agents/skills/. Use with care: foreign skills will be"
    echo " deleted too.)"
  fi
  echo "=== cleanup complete ==="
  echo ""
fi

# Opt-in catalog (copy from repo)
copy_optin_catalog

# Helper scripts on PATH
install_scripts

# Default artefacts
install_defaults

# Python package (uv tool install -e .). Idempotent.
install_python_package

# External CLIs (catalog-driven install + wrapper generation).
install_external_clis

# Pinned pi extensions (catalog-driven, best effort).
install_pi_extensions

if [[ "$DRY_RUN" == true ]]; then
  echo "(dry-run — no files were copied; settings preview at /tmp/install-dryrun-settings.json)"
fi