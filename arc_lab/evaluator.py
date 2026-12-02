"""Trusted synthetic evaluator. The candidate is an enum, never executable code."""

import json
import random
import sys
import time


def confine():
    """Lock the pure computation phase to existing descriptors and memory on Linux."""
    import ctypes
    import errno
    import resource

    if sys.platform != "linux":
        raise RuntimeError("a Linux evaluator with libseccomp is required")
    resource.setrlimit(resource.RLIMIT_CPU, (2, 2))
    resource.setrlimit(resource.RLIMIT_AS, (128 << 20, 128 << 20))
    lib = ctypes.CDLL("libseccomp.so.2")
    ptr = ctypes.c_void_p
    lib.seccomp_init.argtypes = [ctypes.c_uint32]
    lib.seccomp_init.restype = ptr
    lib.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    lib.seccomp_rule_add.argtypes = [ptr, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint]
    lib.seccomp_load.argtypes = [ptr]
    lib.seccomp_release.argtypes = [ptr]
    ctx = lib.seccomp_init(0x00050000 | errno.EPERM)
    if not ctx:
        raise RuntimeError("seccomp unavailable")
    try:
        for name in (
            "read write close fstat lseek brk mmap mremap munmap mprotect madvise "
            "clock_gettime gettimeofday time rt_sigaction rt_sigprocmask rt_sigreturn "
            "sigaltstack futex exit exit_group getpid gettid"
        ).split():
            number = lib.seccomp_syscall_resolve_name(name.encode())
            if number >= 0 and lib.seccomp_rule_add(ctx, 0x7FFF0000, number, 0):
                raise RuntimeError("cannot install evaluator policy")
        if lib.seccomp_load(ctx):
            raise RuntimeError("cannot activate evaluator policy")
    finally:
        lib.seccomp_release(ctx)


def measure(task, method, seed):
    rng = random.Random(seed)
    if task == "signal":
        samples = [rng.randrange(-1000, 1001) for _ in range(256)]
        stops = [rng.randrange(1, len(samples) + 1) for _ in range(128)]
        expected = [max(samples[:stop]) for stop in stops]
        start = time.perf_counter_ns()
        if method == "scan":
            answers = [max(samples[:stop]) for stop in stops]
            inspections = sum(stops)
        elif method == "memoize":
            cache = {}
            answers = []
            inspections = len(stops)
            for stop in stops:
                if stop not in cache:
                    cache[stop] = max(samples[:stop])
                    inspections += stop
                answers.append(cache[stop])
        elif method == "index":
            peaks = []
            for sample in samples:
                peaks.append(max(peaks[-1], sample) if peaks else sample)
            answers = [peaks[stop - 1] for stop in stops]
            inspections = len(samples) + len(stops)
        elif method == "constant":
            answers = [0] * len(stops)
            inspections = 0
        else:
            raise ValueError("unregistered treatment")
        return dict(
            seed=seed,
            inspections=inspections,
            elapsed_ns=time.perf_counter_ns() - start,
            cases=len(stops),
            errors=sum(x != y for x, y in zip(expected, answers)),
        )
    rows = [rng.randrange(48) for _ in range(256)]
    queries = [rng.randrange(64) for _ in range(128)] + [rows[0], 64]
    reference = [rows.count(q) if task == "count" else int(q in rows) for q in queries]
    start = time.perf_counter_ns()
    inspections = 0
    answers = []
    if method == "index":
        table = {}
        for value in rows:
            table[value] = table.get(value, 0) + 1
        inspections += len(rows)
    cache = {}
    for q in queries:
        if method == "memoize":
            inspections += 1
            if q in cache:
                answers.append(cache[q])
                continue
        if method in ("scan", "memoize"):
            found = 0
            for v in rows:
                inspections += 1
                if v == q:
                    found += 1
                    if task == "lookup":
                        break
        elif method == "index":
            inspections += 1
            found = table.get(q, 0)
        elif method == "constant":
            found = 0
        else:
            raise ValueError("unregistered treatment")
        answer = found if task == "count" else int(bool(found))
        answers.append(answer)
        if method == "memoize":
            cache[q] = answer
    return dict(
        seed=seed,
        inspections=inspections,
        elapsed_ns=time.perf_counter_ns() - start,
        cases=len(queries),
        errors=sum(a != b for a, b in zip(answers, reference)),
    )


if __name__ == "__main__":
    plan = json.load(sys.stdin)
    confine()
    if plan["task"] not in ("count", "lookup", "signal"):
        raise SystemExit(2)
    print(
        json.dumps(
            {
                m: [measure(plan["task"], m, seed) for seed in plan["seeds"]]
                for m in ("scan", plan["candidate"])
            }
        )
    )
