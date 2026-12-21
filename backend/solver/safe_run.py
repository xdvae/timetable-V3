"""Crash-proof timetable generation for small servers.

On a big machine generation runs exactly as before. On a small one (less than
SAFE_MEMORY_THRESHOLD_MB of memory, e.g. Render's free 512 MB / 0.1 CPU
instance) three things change so a run can be slow but never fails:

1. A complete timetable is built first with the greedy builder (a few MB,
   a couple of CPU-seconds). It obeys every hard rule, so there is always a
   valid answer to fall back on.
2. CP-SAT then runs in a separate *process* with a memory cap. If it is too
   slow, runs out of memory, or the process is killed, only that child dies:
   the web server keeps running and the greedy timetable is used instead.
3. Time limits are counted in CPU time: on a server that gets 10% of a CPU
   the wall-clock limit is stretched accordingly (capped by SOLVER_MAX_WALL_SECONDS).

Environment:
  SOLVER_ISOLATE=auto|1|0        auto (default): only on small servers
  SAFE_MEMORY_THRESHOLD_MB=1536  what counts as "small"
  SOLVER_MAX_WALL_SECONDS=1800   longest a single run may take on a slow CPU
  SOLVER_OPTIMISER_MIN_MB=900    below this, skip CP-SAT and use the greedy
                                 timetable directly (it cannot fit anyway)
"""
import multiprocessing
import os
import time

_GOOD = ("OPTIMAL", "FEASIBLE")


def _read(path):
    try:
        with open(path) as fh:
            return fh.read().strip()
    except OSError:
        return None


def memory_limit_mb():
    if os.environ.get("SAFE_MEMORY_LIMIT_MB"):  # testing / manual override
        return int(os.environ["SAFE_MEMORY_LIMIT_MB"])
    for path in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
        raw = _read(path)
        if raw and raw.isdigit() and int(raw) < (1 << 50):
            return int(raw) // (1024 * 1024)
    return None


def memory_used_mb():
    if os.environ.get("SAFE_MEMORY_LIMIT_MB"):  # testing: this process only
        for line in (_read("/proc/self/status") or "").splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) // 1024
    for path in ("/sys/fs/cgroup/memory.current", "/sys/fs/cgroup/memory/memory.usage_in_bytes"):
        raw = _read(path)
        if raw and raw.isdigit():
            return int(raw) // (1024 * 1024)
    return None


def cpu_fraction():
    """Share of one CPU this container may use (1.0 when unlimited)."""
    if os.environ.get("SAFE_CPU_FRACTION"):  # testing / manual override
        return max(0.02, min(1.0, float(os.environ["SAFE_CPU_FRACTION"])))
    raw = _read("/sys/fs/cgroup/cpu.max")
    if raw:
        parts = raw.split()
        if len(parts) == 2 and parts[0] != "max":
            try:
                return max(0.02, min(1.0, int(parts[0]) / int(parts[1])))
            except (ValueError, ZeroDivisionError):
                pass
    quota, period = _read("/sys/fs/cgroup/cpu/cpu.cfs_quota_us"), _read("/sys/fs/cgroup/cpu/cpu.cfs_period_us")
    try:
        if quota and period and int(quota) > 0:
            return max(0.02, min(1.0, int(quota) / int(period)))
    except ValueError:
        pass
    return 1.0


def is_small_server():
    mode = os.environ.get("SOLVER_ISOLATE", "auto").strip().lower()
    if mode in ("1", "true", "yes", "on"):
        return True
    if mode in ("0", "false", "no", "off"):
        return False
    limit = memory_limit_mb()
    try:
        threshold = int(os.environ.get("SAFE_MEMORY_THRESHOLD_MB", "1536"))
    except ValueError:
        threshold = 1536
    return (limit is not None and limit < threshold) or cpu_fraction() < 0.5


def wall_time_limit(cpu_seconds):
    """Wall-clock limit that gives the solver `cpu_seconds` of real CPU."""
    try:
        cap = int(os.environ.get("SOLVER_MAX_WALL_SECONDS", "1800"))
    except ValueError:
        cap = 1800
    if not is_small_server():
        return cpu_seconds
    return int(min(cap, max(cpu_seconds, cpu_seconds / cpu_fraction())))


def _vm_size_bytes():
    for line in (_read("/proc/self/status") or "").splitlines():
        if line.startswith("VmSize:"):
            return int(line.split()[1]) * 1024
    return None


def _child(conn, func, kwargs, mem_cap_mb):
    try:
        if mem_cap_mb:
            os.environ["SOLVER_MAX_MEMORY_MB"] = str(mem_cap_mb)
            # Hard cap: the optimiser may grow by at most mem_cap_mb. Past
            # that its allocations fail and only this child process dies.
            try:
                import resource
                base = _vm_size_bytes()
                if base:
                    lim = base + mem_cap_mb * 1024 * 1024
                    resource.setrlimit(resource.RLIMIT_AS, (lim, lim))
            except Exception:
                pass
        os.environ["SOLVER_MAX_WORKERS"] = "1"
        conn.send(("ok", func(**kwargs)))
    except BaseException as exc:  # report, never hang the parent
        try:
            conn.send(("error", repr(exc)))
        except Exception:
            pass
    finally:
        conn.close()


def _in_child(func, kwargs, timeout):
    limit = memory_limit_mb()
    cap = None
    if limit:
        used = memory_used_mb() or 0
        # Leave the web server and a safety margin; never below 150 MB.
        cap = max(150, limit - max(used, 120) - 90)
    try:
        ctx = multiprocessing.get_context("fork")
    except ValueError:
        return None, "process isolation unavailable"
    parent, child = ctx.Pipe(duplex=False)
    proc = ctx.Process(target=_child, args=(child, func, kwargs, cap), daemon=True)
    proc.start()
    child.close()
    deadline = time.monotonic() + timeout
    result = None
    while time.monotonic() < deadline:
        if parent.poll(1.0):
            try:
                result = parent.recv()
            except EOFError:
                result = None
            break
        if not proc.is_alive():
            break
    if proc.is_alive():
        proc.kill()
    proc.join(5)
    parent.close()
    if result is None:
        code = proc.exitcode
        why = ("ran out of memory" if code in (-9, -6, 134, 137) else
               "took too long" if time.monotonic() >= deadline else f"stopped (exit {code})")
        return None, f"The optimiser {why}"
    kind, value = result
    if kind != "ok":
        if "MemoryError" in str(value) or "bad_alloc" in str(value):
            return None, "The optimiser ran out of memory"
        return None, f"The optimiser failed: {value}"
    return value, None


def run_safely(func, solve_args):
    """Run `func(**solve_args)` (run_scheduler) so that a small server can
    never lose the run. Returns (status, placements, message)."""
    if not is_small_server():
        return func(**solve_args)

    from backend.solver.runner import greedy_timetable

    cpu_limit = int(solve_args.get("time_limit_seconds") or 120)
    wall = wall_time_limit(cpu_limit)
    args = dict(solve_args, time_limit_seconds=wall)

    fallback = None
    # The greedy budget is CPU time too: stretch it on a throttled CPU.
    os.environ.setdefault("SOLVER_GREEDY_SECONDS",
                          str(int(min(180, max(20, 20 / cpu_fraction())))))
    try:
        g = greedy_timetable(**args)
        if g[0] in _GOOD and g[1]:
            fallback = g
    except Exception:
        fallback = None

    limit = memory_limit_mb()
    try:
        skip_below = int(os.environ.get("SOLVER_OPTIMISER_MIN_MB", "900"))
    except ValueError:
        skip_below = 900
    if fallback is not None and limit is not None and limit < skip_below:
        # The full optimiser needs ~650 MB on a campus-sized model: on a
        # smaller server it can only crash, so don't spend minutes trying.
        return fallback[0], fallback[1], None
    result, problem = _in_child(func, args, timeout=wall + 120)
    if result is not None:
        status = result[0]
        if status in _GOOD:
            return result
        if status == "PARTIAL" and fallback is None:
            return result
        if fallback is None:
            return result
    if fallback is not None:
        note = "Basic timetable (the server was too small or slow to optimise it further)."
        if problem:
            note = f"{problem}; using the basic timetable, which follows every hard rule."
        return fallback[0], fallback[1], note
    if problem:
        return "UNKNOWN", [], f"{problem}. Please try again."
    return result
