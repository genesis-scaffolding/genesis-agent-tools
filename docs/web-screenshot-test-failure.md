# `test_default_screenshot_path_uses_local_time` — investigation

**Status:** fixed. See "Resolution" at the end of this document.
**Date:** 2026-10-23 (investigation), 2026-10-23 (fix)
**Suite state on `master` (`a6b238b`):** `1 failed, 1584 passed in 42.02s` — the only
failure is `tests/web/test_screenshot.py::test_default_screenshot_path_uses_local_time`.

---

## 1. Reproduction

```bash
cd /home/gentran/Documents/my-agent-skills
uv run pytest tests/web/test_screenshot.py -x
```

```
collected 7 items
tests/web/test_screenshot.py .....F

_________________ test_default_screenshot_path_uses_local_time _________________

tmp_path = PosixPath('/tmp/pytest-of-gentran/pytest-29/test_default_screenshot_path_u0')

    def test_default_screenshot_path_uses_local_time(tmp_path) -> None:
        path = default_screenshot_path(
            "https://example.com/path",
            cwd=tmp_path,
            now=datetime(2026, 9, 10, 14, 49, tzinfo=ZoneInfo("Australia/Adelaide")),
        )
>       assert path.name == "example.com-20260910-144900.png"
E       AssertionError: assert 'example.com-...10-154900.png' == 'example.com-...10-144900.png'
E
E         - example.com-20260910-144900.png
E         ?                       ^
E         + example.com-20260910-154900.png
E         ?                       ^

tests/web/test_screenshot.py:122: AssertionError
```

The produced stamp is exactly **one hour later** than expected (`15:49` vs `14:49`).

## 2. Root cause

### Machine / environment facts

```
$ date
Fri Oct 23 03:38:59 PM ACDT 2026

$ timedatectl
  Local time:   Fri 2026-10-23 15:38:59 ACDT
  Universal time: Fri 2026-10-23 05:08:59 UTC
  Time zone:    Australia/Adelaide (ACDT, +1030)

$ cat /etc/localtime  ->  /usr/share/zoneinfo/Australia/Adelaide
$ env | grep -i '^TZ'   ->  (no TZ variable set)
```

So the machine's zone is `Australia/Adelaide`, the current offset is **+10:30 (ACDT,
daylight)**, and `TZ` is **not** exported in the environment.

### What the test expects

`tests/web/test_screenshot.py:116-122` injects a *fixed* instant —
`2026-09-10 14:49+09:30` — and asserts the filename carries the same wall-clock
reading, `...-20260910-144900.png`. The intent ("uses local time") is: *the stamp
is the local wall-clock reading of the instant*.

### What the code does

`src/my_extensions/web/screenshot.py:137-153`:

```python
target_tz = resolve_local_timezone()
stamp = (now or datetime.now(target_tz)).astimezone(target_tz).strftime("%Y%m%d-%H%M%S")
```

The instant is converted into "the process's local timezone" as resolved by
`resolve_local_timezone()` (`src/my_extensions/utils/dates.py:26-41`):

```python
configured = os.environ.get("TZ")
if configured:
    try:
        return ZoneInfo(configured)          # <- real IANA zone, DST-correct
    except ZoneInfoNotFoundError:
        pass
local_tz = datetime.now().astimezone().tzinfo   # <- FIXED OFFSET, no DST rules
return local_tz if local_tz is not None else timezone.utc
```

`datetime.now().astimezone().tzinfo` yields a **fixed-offset** `timezone` object
snapshot of the offset *right now* — it is **not** a `ZoneInfo`, so it carries no
DST transition rules. Measured:

```
resolve_local_timezone() -> datetime.timezone(datetime.timedelta(seconds=37800), 'ACDT')
input                    -> 2026-09-10 14:49:00+09:30   (utcoffset 9:30, i.e. ACST — standard time)
code result              -> 20260910-154900
with ZoneInfo('Australia/Adelaide') -> 20260910-144900   (correct)
```

The injected instant is in **September = ACST (+09:30)**; the machine is currently in
**October = ACDT (+10:30)**. Converting the instant with the *current* fixed offset
(+10:30) instead of the offset that was actually in force at that instant (+09:30)
adds a spurious hour: `14:49 → 15:49`.

### Why the `TZ` environment variable makes the difference

The `TZ` branch returns a real `ZoneInfo`, so DST rules apply and the conversion is
correct. Verified by re-running the same test under different `TZ` values:

| `TZ` value              | result                                    |
|-------------------------|-------------------------------------------|
| *(unset — system zone)* | **FAIL** (`154900` vs `144900`)          |
| `Australia/Adelaide`    | **PASS** (`144900`)                        |
| `UTC`                   | FAIL (converts to `051900`)               |
| `America/New_York`      | FAIL (converts to `001900`)               |
| `Australia/Brisbane`    | FAIL (+10:00, no DST → `054900`)          |

So the test only passes when the process's local zone is Adelaide (or at the same
offset as Adelaide at that instant) **and** the zone is resolved with DST rules.

## 3. Classification

**Both (a) and (b) — a genuine code bug with an over-coupled test expectation.
Not a pure (c) environment artifact.**

### (a) Genuine code bug — `resolve_local_timezone()` loses DST rules

`src/my_extensions/utils/dates.py:39` returns a *fixed-offset* `timezone` instead of a
`ZoneInfo` whenever `TZ` is not exported. Any conversion of an instant that is **not
"now"** is then off by the DST delta (1 hour in Adelaide, 1 hour in most European
zones, etc.). This is not confined to the screenshot path — it also mis-renders
displayed timestamps:

```
format_for_display(datetime(2026, 7, 16, 1, 0, tzinfo=ZoneInfo("America/Los_Angeles")))
  -> 2026-07-16 18:30 ACDT      (code)
  -> 2026-07-16 17:30 ACST      (correct Adelaide wall clock for that instant)
```

The zone *label* is wrong too (a July Adelaide instant is labelled `ACDT`).

**Recommended fix direction (not implemented):**
make `resolve_local_timezone()` return a real IANA zone for the system zone —
e.g. resolve `/etc/localtime` (symlink target → `ZoneInfo("Australia/Adelaide")`) or
read `/etc/timezone`, or add a `tzlocal`-style dependency; keep the `TZ` env
override as the first choice and fall back to `timezone.utc` only if the system zone
cannot be resolved. Do **not** cache the value at import time if DST transitions
matter across a long-lived process.

### (b) Test bug — the assertion hardcodes the machine's timezone

`tests/web/test_screenshot.py:116-122` asserts a *specific* local wall clock
(`144900`) while relying on the process's local zone happening to equal the zone of
the injected `now` (`Australia/Adelaide`). Under `TZ=UTC` the very same code path
legitimately yields `051900`, and the test would fail even with the DST bug fixed.
The test is therefore machine-dependent in two ways: it needs the machine's zone to
match the injected zone, and it does not control the zone it depends on.

**Recommended fix direction (not implemented):**
make the test hermetic — `monkeypatch.setenv("TZ", "Australia/Adelaide")` (the
`TZ` branch already returns a DST-correct `ZoneInfo`), or better, give
`default_screenshot_path()` an explicit `tz=` parameter and assert against that.
Additionally add a regression case whose instant lies in the *other* DST period of
the same zone (e.g. a July instant while the machine is in October), which is
exactly the case that exposes the fixed-offset bug.

### (c) Environment artifact?

Only as a *trigger*, not as the cause. The container happens to be in a DST period
(ACDT) while the injected instant is in a standard-time period (ACST), which is why
the delta is exactly one hour. On a machine in standard time right now the same code
would silently produce the *correct* answer for this particular instant and the bug
would stay hidden — which is precisely why it has survived.

**Net:** the correct fix is (a) — make the timezone resolver DST-correct — plus (b)
— make the test independent of the machine's timezone. Fixing only (b) (e.g.
pinning `TZ` in the test) would hide the underlying production bug.

## 4. Sibling latent issues (same root assumption elsewhere)

| File:line | Issue | Impact |
|---|---|---|
| `src/my_extensions/utils/dates.py:39` | `datetime.now().astimezone().tzinfo` → fixed-offset `timezone` | **Root cause.** All `format_for_display` / `format_iso_for_display` / `format_local_date` conversions of non-"now" instants are off by the DST delta and carry the wrong zone abbreviation. |
| `src/my_extensions/genesis/dates.py:56` | Same fixed-offset fallback in `resolve_timezone()` (annotated `-> ZoneInfo` but returns `timezone` — a type lie) | Genesis day-boundary maths (`dates.py:398` `format_local_date`, `queries.py:197/230`, `overview.py:813`, `formatters.py:51`) can attribute events to the wrong local day around midnight in the DST-mismatch window. |
| `src/my_extensions/genesis/dates.py:46-57` | The resolved tz is cached in the module-global `_tz_cache` | The offset is frozen for the process lifetime; a process that spans a DST transition keeps the stale offset even after the (a) fix, unless the cache is made zone-based (a `ZoneInfo` handles DST automatically) or invalidated. |
| `src/my_extensions/arxiv/atom.py:213` | `resolve_local_timezone()` used to convert a paper's publication timestamp to a local date | A paper published near local midnight can be listed under the wrong date for the same DST reason. |
| `src/my_extensions/web/extract.py:234` | `format_iso_for_display((now or datetime.now)(), tz)` → `fetched_at` | The `fetched_at` field is rendered with the fixed-offset zone; the *label* can be wrong (`ACDT` for a standard-time instant) and the offset can be wrong by an hour for any non-"now" value. |
| `src/my_extensions/web/screenshot.py:151-152` | The failing path itself | Filename stamp off by one hour for any instant outside the current DST period. Production calls use `now=None` (i.e. "now"), so the *default* path is currently correct — the defect is exposed via the injectable `now` and via the shared resolver. |
| `tests/web/test_screenshot.py:116-122` | Asserts a hardcoded local wall clock without pinning the process timezone | Fails on any machine whose local zone is not `Australia/Adelaide`; would fail under `TZ=UTC` even after the code fix. |
| `tests/utils/test_dates.py:57-61` | Only exercises `resolve_local_timezone()` with `TZ` monkeypatched | The system-zone fallback branch (the buggy one) has no coverage — which is why the bug was never caught. |

Note: `src/my_extensions/gac/dates.py:70` (`value.astimezone()`) and
`src/my_extensions/gac/formatters.py:93` (`datetime.now().astimezone()`) are **not**
affected — converting an aware datetime with `astimezone()` (no argument) consults
the platform's zone rules and handles DST correctly. `src/my_extensions/web/cli.py`
audit timestamps use `datetime.now(timezone.utc)` and are likewise unaffected.

## 5. Reproduction script (throwaway, `/tmp` only)

```python
from datetime import datetime
from zoneinfo import ZoneInfo
from my_extensions.utils.dates import resolve_local_timezone

tz = resolve_local_timezone()          # -> datetime.timezone(+10:30, 'ACDT')  (fixed offset!)
now = datetime(2026, 9, 10, 14, 49, tzinfo=ZoneInfo("Australia/Adelaide"))
print(now.astimezone(tz).strftime("%Y%m%d-%H%M%S"))            # 20260910-154900  (wrong)
print(now.astimezone(ZoneInfo("Australia/Adelaide")).strftime("%Y%m%d-%H%M%S"))  # 20260910-144900
```

## 6. Resolution

Fixed in the same repository, in the commit that closed this issue:

- `src/my_extensions/utils/dates.py` — `resolve_local_timezone()` now returns a
  real IANA `ZoneInfo`:
  1. `TZ` env var (validated with `ZoneInfo`; an invalid value warns and
     falls back to the system zone),
  2. the system zone, resolved from the `/etc/localtime` symlink target and
     then `/etc/timezone`,
  3. UTC (documented in the code) — never a fixed-offset snapshot.
- `src/my_extensions/genesis/dates.py` — `resolve_timezone()` now delegates to
  the shared resolver; the module-global `_tz_cache` is gone and
  `reset_timezone_cache()` is a documented no-op kept for compatibility.
- `arxiv/atom.py`, `web/extract.py`, `web/screenshot.py` — all consume the
  shared resolver, so they are fixed transitively.
- Tests: `tests/utils/test_dates.py`, `tests/web/test_screenshot.py`,
  `tests/genesis/test_dates.py` (plus a hermeticity fix in
  `tests/arxiv/test_atom.py`).
