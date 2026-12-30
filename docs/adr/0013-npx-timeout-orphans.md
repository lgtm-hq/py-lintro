# ADR-0013: Processes npx leaves behind on a timeout

## Status

Accepted

## Context

When an npx fallback run times out, lintro kills its direct child, `npx`, and waits for
it. Processes npx started, such as an install script or a nested npm, are not stopped.
If one of them keeps writing into the per-pin cache entry by absolute path, it recreates
the entry after lintro's cleanup removed it and released the install lock
([#3548](https://github.com/lgtm-hq/py-lintro/issues/3548)). The next run then found an
entry without `package-lock.json` and refused it, or it installed the pin while the
leftover process wrote into the fresh entry, and the check after the run reported the
results as untrusted.

The owner rejected two designs while reviewing #3532 (2026-11-19):

- Starting npx in its own session or process group cuts it off from the terminal's
  Ctrl-C, so parallel runs and `lintro watch` took 20 to 30 seconds to exit, and
  hand-written signal forwarding lost signals.
- Reading the process table and stopping descendants by pid needs identity checks
  against pid reuse, and can leave a process stopped for good when its parent is killed
  between the stop and the kill.

Two options were left:

1. Accept that lintro does not stop those processes, and make the next run robust: treat
   writes that are still happening as an install in progress, wait for them within the
   existing wait budget, then repair.
2. On Linux only, use a cgroup or `PR_SET_CHILD_SUBREAPER` to find and stop descendants
   without pid reuse risk, and keep the limitation on macOS and Windows.

Option 2 changes process-wide state. A subreaper flag set on the lintro process makes
every orphaned descendant of a library caller reparent to that caller, which never reaps
them. A cgroup needs delegated cgroup v2 access that CI runners and containers often
lack. Neither helps on macOS, where most local runs happen.

## Decision

Lintro takes option 1. It signals no process except the `npx` it spawned, exactly as
before. A run that is about to install a pin cold holds the exclusive per-pin install
lock and first waits until `<cache>/_npx` has gone `UNFINISHED_QUIET_SECONDS` (2
seconds) without a change, within the tool's timeout. Any entry without
`package-lock.json` counts as an unfinished install and is removed rather than refused;
then the cache is checked again. The wait counts against the tool's timeout, and the npx
child gets only what is left of it. Code lives in `await_settled` and `verified_cache`
(`lintro/utils/npx_integrity.py`) and `_settle_cold` and `child_timeout`
(`lintro/utils/npx_call.py`).

## Consequences

- After a timeout during a cold install, the next run succeeds while the leftover
  process still writes. It waits for the writes to stop, then installs afresh, as
  `test_an_install_script_that_outlives_the_timeout_does_not_refuse_the_next_run` shows.
  A process that writes nothing, or whose writes go into the removed directory, costs no
  wait.
- Spawning and signal handling are unchanged. Measured on macOS with npm 11.21.3,
  through `run_subprocess` on a cold install in its own job group, the results were
  identical before and after. Ctrl-C (SIGINT to the group) exited in 0.03 s, SIGHUP to
  the group at once; neither left a process behind. SIGTERM to lintro alone exited at
  once and left npx running, as it already did on `main`.
- A cold install pays up to the quiet period when `_npx` changed within the last two
  seconds, which happens after a timeout's cleanup or a repair. A fresh or idle cache
  pays nothing. Changes lintro makes to the `_npx` root itself never start a wait:
  creating the root, or removing an entry that had already settled. Lintro records the
  root as it left it, and ignores the root's times while they still match that record.
  Entries and everything in them always count, so an entry another process recreates is
  still seen.
- A file or directory that vanishes while lintro scans the cache counts as a write, so
  churn keeps the wait going. Only a missing `_npx` root ends the wait at once. Any
  other read error fails the run as incomplete.
- The wait and the child share one budget: the tool's timeout. The child gets the time
  that is left, and when none is left it is not started; the run is reported as a
  timeout. The 300-second ceiling on lock waits still applies.
- Writes that outlast the tool's timeout fail the run as incomplete ("still being
  written"), never as a pass or as tampering. The repair loop checks the same deadline
  between passes.
- Limit: a leftover process that stays quiet for longer than the quiet period and then
  writes into the new entry while the tool runs is not seen in advance. The check after
  the run still reports those results as untrusted. `--ignore-scripts` on every npx
  fallback keeps install scripts, the usual source of such a process, from running.
- Revisit if leftover writers show up in practice despite `--ignore-scripts`, or if
  lintro gains a supervisor process where a Linux subreaper would not affect library
  callers.

## Update: lintro now ends what npx started (#3980)

On macOS and Linux a tool started through the shared runner, npx tools included, now
leads its own process group, which lintro ends on a timeout and on Ctrl-C, SIGTERM,
SIGHUP or SIGQUIT. The statements above that lintro signals only `npx` and leaves signal
handling unchanged no longer hold. The faults that ruled this out do not return:
lintro's signal handler passes Ctrl-C on whichever thread runs the tool, and where it
cannot, the tool stays in lintro's group. Only pytest, when another program starts it on
a thread of its own, still misses Ctrl-C, as it did before. No process is found by name
or by a pid that may have been reused: the group's id is the pid of a child not yet
reaped. Waiting for unfinished installs stays, for a process that left the group. Side
effects and exceptions are in
[Troubleshooting](../troubleshooting.md#a-tool-cannot-ask-for-a-password-or-ignores-ctrl-z).

## References

- [#3548](https://github.com/lgtm-hq/py-lintro/issues/3548): the issue and the owner
  decision.
- [#3530](https://github.com/lgtm-hq/py-lintro/issues/3530) and
  [#3532](https://github.com/lgtm-hq/py-lintro/pull/3532): unfinished cold installs, and
  the rejected designs.
- `lintro/utils/npx_call.py`, `lintro/utils/npx_integrity.py`,
  `lintro/utils/npx_unfinished.py`.
- `tests/unit/utils/test_npx_settle_unfinished.py`,
  `tests/unit/utils/test_npx_unfinished_install.py`.
