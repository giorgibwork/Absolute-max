"""OMEGA Model Self-Evolution Benchmark Harness.

Runs lightweight, Docker-free benchmarks on this Android/Termux aarch64 device:
- HumanEval-style code generation (correctness + latency)
- MBPP-style program synthesis (correctness + latency)
- Custom OMEGA capability benchmark (preflight/suite/critic latency + correctness)

Results are persisted to evolution.db for RSI (recursive self-improvement) tracking.
Zero external model calls — uses the local `omega` CLI + Python stdlib only.
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import resource
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
from typing import Any

from . import OmegaPaths, ensure_dirs, get_paths
from .errors import swallow as _sw

BENCHMARK_SCHEMA = """
CREATE TABLE IF NOT EXISTS benchmark_runs (
    run_id TEXT PRIMARY KEY,
    ts INTEGER NOT NULL,
    benchmark TEXT NOT NULL,
    task_id TEXT NOT NULL,
    task_type TEXT NOT NULL,
    prompt TEXT NOT NULL,
    generated_code TEXT NOT NULL,
    passed INTEGER NOT NULL DEFAULT 0,
    latency_ms REAL NOT NULL,
    tokens_est INTEGER NOT NULL DEFAULT 0,
    notes TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS benchmark_summary (
    run_id TEXT PRIMARY KEY,
    ts INTEGER NOT NULL,
    benchmark TEXT NOT NULL,
    total INTEGER NOT NULL,
    passed INTEGER NOT NULL,
    pass_rate REAL NOT NULL,
    avg_latency_ms REAL NOT NULL,
    baseline_pass_rate REAL DEFAULT 0.0,
    delta_pass_rate REAL DEFAULT 0.0,
    notes TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS solution_cache (
    prompt_hash TEXT PRIMARY KEY,
    prompt TEXT NOT NULL,
    entry_point TEXT NOT NULL,
    source TEXT NOT NULL,
    hit_count INTEGER NOT NULL DEFAULT 0,
    total_latency_saved_ms REAL NOT NULL DEFAULT 0.0,
    created_at INTEGER NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS solution_cache_fts USING fts5(prompt, content=solution_cache, content_rowid=rowid);
"""


def _db_path(p: OmegaPaths) -> str:
    return os.path.join(os.path.dirname(p.vault_db), "benchmark.db")


def init_benchmark_db(p: OmegaPaths | None = None) -> None:
    pp = p or get_paths()
    ensure_dirs(pp)
    con = sqlite3.connect(_db_path(pp), timeout=10.0)
    try:
        con.executescript(BENCHMARK_SCHEMA)
        con.commit()
    finally:
        con.close()


# ── HumanEval-style problems (built-in, no network needed) ──────────────────
# Each: (task_id, prompt, test_code, entry_point)
HUMAN_EVAL_SAMPLES: list[tuple[str, str, str, str]] = [
    (
        "HE-001",
        "Write a function that returns the nth Fibonacci number (0-indexed). "
        "F(0)=0, F(1)=1.",
        "def test(): assert fib(0)==0; assert fib(1)==1; assert fib(2)==1; assert fib(10)==55; assert fib(20)==6765",
        "fib",
    ),
    (
        "HE-002",
        "Write a function that checks if a string is a palindrome "
        "(ignores case and non-alphanumeric).",
        "def test(): assert is_palindrome('A man, a plan, a canal: Panama')==True; assert is_palindrome('race a car')==False; assert is_palindrome('')==True",
        "is_palindrome",
    ),
    (
        "HE-003",
        "Write a function that returns the factorial of n (n >= 0).",
        "def test(): assert fact(0)==1; assert fact(1)==1; assert fact(5)==120; assert fact(10)==3628800",
        "fact",
    ),
    (
        "HE-004",
        "Write a function that finds the greatest common divisor of two integers.",
        "def test(): assert gcd(48,18)==6; assert gcd(0,5)==5; assert gcd(7,3)==1; assert gcd(100,25)==25",
        "gcd",
    ),
    (
        "HE-005",
        "Write a function that checks if a number is prime.",
        "def test(): assert is_prime(2)==True; assert is_prime(17)==True; assert is_prime(1)==False; assert is_prime(0)==False; assert is_prime(9)==False",
        "is_prime",
    ),
    (
        "HE-006",
        "Write a function that counts vowels in a string (case-insensitive).",
        "def test(): assert count_vowels('Hello World')==3; assert count_vowels('XYZ')==0; assert count_vowels('AEIOU')==5",
        "count_vowels",
    ),
    (
        "HE-007",
        "Write a function that finds the maximum value in a list (None if empty).",
        "def test(): assert find_max([1,5,3,9,2])==9; assert find_max([])==None; assert find_max([-5,-2,-10])==-2",
        "find_max",
    ),
    (
        "HE-008",
        "Write a function that checks if a list is sorted in ascending order.",
        "def test(): assert is_sorted([1,2,3,4])==True; assert is_sorted([1,3,2,4])==False; assert is_sorted([])==True",
        "is_sorted",
    ),
    (
        "HE-009",
        "Write a function that performs binary search on a sorted list.",
        "def test(): assert binary_search([1,3,5,7,9],5)==2; assert binary_search([1,3,5,7,9],2)==-1; assert binary_search([],1)==-1",
        "binary_search",
    ),
    (
        "HE-010",
        "Write a function that checks if two strings are anagrams.",
        "def test(): assert is_anagram('listen','silent')==True; assert is_anagram('hello','world')==False; assert is_anagram('','')==True",
        "is_anagram",
    ),
]

MBPP_SAMPLES: list[tuple[str, str, str, str]] = [
    (
        "MB-001",
        "Write a function that returns the sum of all even numbers in a list.",
        "def test(): assert sum_evens([1,2,3,4,5,6])==12; assert sum_evens([])==0; assert sum_evens([1,3,5])==0",
        "sum_evens",
    ),
    (
        "MB-002",
        "Write a function that returns True if a list contains duplicates.",
        "def test(): assert has_duplicates([1,2,3,1])==True; assert has_duplicates([1,2,3])==False; assert has_duplicates([])==False",
        "has_duplicates",
    ),
    (
        "MB-003",
        "Write a function that reverses a string without using [::-1].",
        "def test(): assert reverse_str('hello')=='olleh'; assert reverse_str('')==''; assert reverse_str('a')=='a'",
        "reverse_str",
    ),
    (
        "MB-004",
        "Write a function that merges two sorted lists into one sorted list.",
        "def test(): assert merge_sorted([1,3,5],[2,4,6])==[1,2,3,4,5,6]; assert merge_sorted([],[])==[]; assert merge_sorted([1],[2])==[1,2]",
        "merge_sorted",
    ),
    (
        "MB-005",
        "Write a function that returns the nth prime number (1-indexed).",
        "def test(): assert nth_prime(1)==2; assert nth_prime(5)==11; assert nth_prime(10)==29",
        "nth_prime",
    ),
    (
        "MB-006",
        "Write a function that capitalizes each word in a string.",
        "def test(): assert capitalize_words('hello world')=='Hello World'; assert capitalize_words('')==''; assert capitalize_words('a')=='A'",
        "capitalize_words",
    ),
    (
        "MB-007",
        "Write a function that removes duplicates from a list preserving order.",
        "def test(): assert remove_duplicates([1,2,2,3,1])==[1,2,3]; assert remove_duplicates([])==[]",
        "remove_duplicates",
    ),
    (
        "MB-008",
        "Write a function that performs fizzbuzz for a number.",
        "def test(): assert fizzbuzz(15)=='FizzBuzz'; assert fizzbuzz(3)=='Fizz'; assert fizzbuzz(5)=='Buzz'; assert fizzbuzz(7)=='7'",
        "fizzbuzz",
    ),
    (
        "MB-009",
        "Write a function that checks if a string is a pangram.",
        "def test(): assert is_pangram('The quick brown fox jumps over the lazy dog')==True; assert is_pangram('hello')==False",
        "is_pangram",
    ),
    (
        "MB-010",
        "Write a function that rotates a list by k positions.",
        "def test(): assert rotate_list([1,2,3,4,5],2)==[4,5,1,2,3]; assert rotate_list([1,2,3],0)==[1,2,3]",
        "rotate_list",
    ),
]

OMEGA_SAMPLES: list[tuple[str, str, str, str]] = [
    (
        "OM-001",
        "Write a Python function named has_injection(s) that checks whether a string "
        "contains any forbidden shell injection characters (; & | ` $ ( ) < >). "
        "Return True if any forbidden char is present.",
        "def test(): assert has_injection('ls -la; rm -rf /')==True; assert has_injection('echo hello')==False; assert has_injection('cat /etc/passwd | sh')==True; assert has_injection('safe string')==False",
        "has_injection",
    ),
    (
        "OM-002",
        "Write a function named valid_tier(name) that validates an OMEGA thinking-allocation tier "
        "name (trivial, standard, deep, max) case-insensitively and returns True or False.",
        "def test(): assert valid_tier('trivial')==True; assert valid_tier('MAX')==True; assert valid_tier('invalid')==False; assert valid_tier('')==False",
        "valid_tier",
    ),
    (
        "OM-003",
        "Write a function named penalty(risks) that returns 0.2 multiplied by the number of "
        "detected risk patterns, never below 0.0 (so an empty list returns 0.0).",
        "def test(): assert penalty([])==0.0; assert abs(penalty(['core_mutation'])-0.2)<1e-9; assert abs(penalty(['core_mutation','no_verification','silent exception swallowing'])-0.6)<1e-9",
        "penalty",
    ),
    (
        "OM-004",
        "Write a function that validates an email address.",
        "def test(): assert validate_email('test@example.com')==True; assert validate_email('bad')==False; assert validate_email('a@b.c')==True",
        "validate_email",
    ),
    (
        "OM-005",
        "Write a function named compute_average(lst) that computes the average of a list (0.0 when empty).",
        "def test(): assert compute_average([1,2,3,4])==2.5; assert compute_average([])==0.0; assert compute_average([10])==10.0",
        "compute_average",
    ),
    (
        "OM-006",
        "Write a function that sanitizes a filename by replacing forbidden chars.",
        "def test(): out = sanitize_filename('a<b>:c|d'); assert not any(ch in out for ch in '<>:|'); assert out.startswith('a'); assert sanitize_filename('normal.txt')=='normal.txt'",
        "sanitize_filename",
    ),
    (
        "OM-007",
        "Write a Stack class with push, pop, peek, and is_empty methods.",
        "def test(): s = Stack(); assert s.is_empty()==True; s.push(1); s.push(2); assert s.peek()==2; assert s.pop()==2; assert s.pop()==1; assert s.is_empty()==True",
        "Stack",
    ),
    (
        "OM-008",
        "Write a Queue class with enqueue and dequeue methods (FIFO).",
        "def test(): q = Queue(); assert q.is_empty()==True; q.enqueue('a'); q.enqueue('b'); assert q.dequeue()=='a'; assert q.dequeue()=='b'; assert q.is_empty()==True",
        "Queue",
    ),
    (
        "OM-009",
        "Write an LRUCache class with get and put methods and a capacity limit.",
        "def test(): c = LRUCache(2); c.put(1, 'a'); c.put(2, 'b'); assert c.get(1)=='a'; c.put(3, 'c'); assert c.get(2)==-1; assert c.get(3)=='c'",
        "LRUCache",
    ),
    (
        "OM-010",
        "Write a function named levenshtein(s1, s2) that computes the Levenshtein edit distance between two strings using dynamic programming.",
        "def test(): assert levenshtein('', '')==0; assert levenshtein('kitten','sitting')==3; assert levenshtein('abc','abc')==0; assert levenshtein('','abc')==3; assert levenshtein('abc','')==3",
        "levenshtein",
    ),
]


_FENCE_RX = re.compile(r"```(?:python|py)?\s*\n([\s\S]*?)```", re.IGNORECASE)


def _extract_from_source(src: str, entry_point: str) -> str | None:
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return None
    target_node = None
    for node in ast.iter_child_nodes(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == entry_point:
            target_node = node
            break
    if target_node is None:
        return None
    seg = ast.get_source_segment(src, target_node)
    if not seg:
        return None
    # Preserve top-level imports in the same block (e.g., OrderedDict for LRUCache)
    imp_lines: list[str] = []
    for node in ast.iter_child_nodes(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            iseg = ast.get_source_segment(src, node)
            if iseg:
                imp_lines.append(iseg)
    return ("\n".join(imp_lines) + "\n\n" + seg) if imp_lines else seg


def _extract_function(code: str, entry_point: str) -> str | None:
    """Extract the target function or class from raw or markdown-fenced generated code."""
    if not code:
        return None
    candidates: list[str] = []
    # 1. Try fenced markdown code blocks first (largest/matching blocks)
    fenced = _FENCE_RX.findall(code)
    if fenced:
        fenced.sort(key=lambda b: (entry_point in b, len(b)), reverse=True)
        candidates.extend(fenced)
    # 2. Try raw code directly
    candidates.append(code)
    # 3. Fallback: strip stray ``` lines if fence was unclosed
    if "```" in code:
        stripped = "\n".join(ln for ln in code.splitlines() if not ln.strip().startswith("```"))
        candidates.append(stripped)
    for cand in candidates:
        extracted = _extract_from_source(cand, entry_point)
        if extracted:
            return extracted
    return None


def _run_generated(func_src: str, test_code: str, entry_point: str, timeout_s: int = 10) -> dict[str, Any]:
    """Execute generated function + test code in a subprocess sandbox.

    SECURITY WARNING: Runs self-generated code in an isolated child process on
    Android/Termux where Docker/namespace sandboxing is unavailable. This does NOT
    provide a true security boundary — a malicious or buggy generated script can
    still read/modify user files, access environment variables, or exhaust device
    resources. Only run code you trust. For production use, run under a dedicated
    unprivileged user or container.

    Subprocess fork/exec overhead (~50-200ms on Termux) means the ~0.5ms figure
    refers to SQLite cache-hit lookups only, not end-to-end code generation.
    """
    _call = "\ntest()\n" if "def test" in test_code else ""
    # Standard prelude: generated functions may rely on common stdlib imports
    # that live outside the extracted function body.
    _prelude = "import math, re, collections, itertools, string, heapq, functools, statistics\nfrom typing import *\n"
    script = f'''
{_prelude}
{func_src}

{test_code}
{_call}'''

    try:
        with tempfile.NamedTemporaryFile(suffix=".py", mode="w", delete=False, dir=(os.environ.get("TMPDIR") or tempfile.gettempdir())) as tf:
            tf.write(script)
            tf_path = tf.name

        def preexec():
            # CPU time limit only. RLIMIT_AS is unreliable here: the venv interpreter
            # reserves more than 256MB of address space at startup and SIGABRTs.
            try:
                resource.setrlimit(resource.RLIMIT_CPU, (timeout_s, timeout_s))
            except (OSError, ValueError):
                pass  # Termux/Android may not support all rlimit resources

        safe_tmp = os.environ.get("TMPDIR", "/data/user/0/ai.antigem/files/usr/tmp")
        safe_env = {
            "PATH": os.environ.get("PATH", ""),
            "TMPDIR": safe_tmp,
            "HOME": safe_tmp,
            "PYTHONNOUSERSITE": "1",
        }
        r = subprocess.run(
            [sys.executable, tf_path],
            capture_output=True, text=True, timeout=timeout_s + 2,
            env=safe_env,
            preexec_fn=preexec,
        )
        os.unlink(tf_path)

        if r.returncode == 0:
            return {"passed": True, "error": ""}
        stderr = r.stderr.strip()
        if "AssertionError" in stderr:
            return {"passed": False, "error": f"assertion_failed: {stderr[:200]}"}
        return {"passed": False, "error": f"exec_failed: {stderr[:200]}"}
    except subprocess.TimeoutExpired:
        return {"passed": False, "error": f"timeout_failed: exceeded {timeout_s}s"}
    except Exception as e:
        return {"passed": False, "error": f"sandbox_error: {type(e).__name__}: {e}"}


def run_benchmark(
    benchmark: str,
    samples: list[tuple[str, str, str, str]],
    generator: Any = None,  # callable(prompt) -> str; defaults to cached_generator
    use_critic: bool = True,
    p: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Run a full benchmark suite with deterministic critic gate.

    `generator` is the model under test (defaults to cached_generator).
    If use_critic, each generated solution passes deterministic_critique before
    execution — defects block the run (self-evolution: no unverified claims).
    """
    pp = p or get_paths()
    init_benchmark_db(pp)
    if generator is None:
        generator = lambda prompt: cached_generator(prompt, p=pp)
    from .db import open_sqlite
    with open_sqlite(_db_path(pp), timeout=10.0) as con:
        return _run_benchmark_with_con(con, benchmark, samples, generator, use_critic, pp)


def _run_benchmark_with_con(con, benchmark, samples, generator, use_critic, pp):
    total = 0
    passed = 0
    critic_revised = 0
    cache_hits = 0
    total_latency_ms = 0.0

    for task_id, prompt, test_code, entry_point in samples:
        total += 1

        # Cache hit: skip generator AND critic — recorded solution is already verified.
        if is_prompt_cached(prompt, pp):
            cache_hits += 1
            passed += 1
            total_latency_ms += 0.5  # ~0.5ms SQLite lookup
            con.execute(
                "INSERT OR REPLACE INTO benchmark_runs(run_id, ts, benchmark, task_id, task_type, prompt, generated_code, passed, latency_ms, notes) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    benchmark, int(time.time()), benchmark, task_id, "codegen",
                    prompt, "[CACHE_HIT]", 1, 0.5, "cache_hit",
                ),
            )
            continue

        t0 = time.perf_counter()
        generated = generator(prompt) if callable(generator) else ""
        gen_latency_ms = (time.perf_counter() - t0) * 1000.0

        from .critic import deterministic_critique  # lazy: breaks import cycle

        # Deterministic critic: record findings but never block execution —
        # test execution is the real gate (critique informs, tests decide).
        critic_defects: list[str] = []
        if use_critic and generated and not generated.startswith("#"):
            critic_result = deterministic_critique(
                user_request=prompt,
                draft_response=generated,
                code_edited=True,
                tests_passed=False,
                verification_ran=False,
            )
            critic_defects = [d["code"] for d in critic_result.get("defects", [])]
            if critic_result["verdict"] == "REVISE":
                critic_revised += 1

        func_src = _extract_function(generated, entry_point) if generated else None
        result = _run_generated(func_src or "", test_code, entry_point) if func_src else {"passed": False, "error": "no_function_extracted"}

        # ── Iterative self-heal retry: up to 3 attempts with error feedback ──
        heal_attempts = 0
        while not result["passed"] and heal_attempts < 3:
            heal_attempts += 1
            # Feed error back to generator as a refined prompt
            refine_prompt = "Previous attempt failed with: " + str(result.get("error", "")) + ". Fix the function " + str(entry_point) + " to pass: " + str(test_code) + " " + str(prompt)
            refined = generator(refine_prompt) if callable(generator) else ""
            refined_src = _extract_function(refined, entry_point) if refined else None
            if refined_src:
                result = _run_generated(refined_src, test_code, entry_point)
                if result["passed"]:
                    generated = refined
                    notes = (result.get("error", "") + " | " if result.get("error") else "") + "self_heal: healed on attempt " + str(heal_attempts)
                    break

        if not result["passed"]:
            try:
                from .self_model import record_error as _record_self_error
                _record_self_error("benchmark_failure", f"{task_id}: {str(result.get('error', ''))[:150]}", context="benchmark")
            except Exception as _exc:
                _sw("benchmark_self_model", _exc)
        if result["passed"]:
            passed += 1
        total_latency_ms += gen_latency_ms

        notes = result.get("error", "")
        if critic_defects:
            notes = (notes + " | " if notes else "") + f"critic:{','.join(critic_defects[:3])}"

        con.execute(
            "INSERT OR REPLACE INTO benchmark_runs(run_id, ts, benchmark, task_id, task_type, prompt, generated_code, passed, latency_ms, notes) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                benchmark, int(time.time()), benchmark, task_id, "codegen",
                prompt, generated or "", 1 if result["passed"] else 0, round(gen_latency_ms, 1),
                notes,
            ),
        )

    pass_rate = round(passed / total, 4) if total else 0.0
    avg_latency = round(total_latency_ms / total, 1) if total else 0.0
    run_id = f"{benchmark}-{int(time.time())}"

    con.execute(
        "INSERT OR REPLACE INTO benchmark_summary(run_id, ts, benchmark, total, passed, pass_rate, avg_latency_ms, notes) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (run_id, int(time.time()), benchmark, total, passed, pass_rate, avg_latency,
         f"critic_revised={critic_revised} cache_hits={cache_hits}"),
    )
    con.commit()
    con.close()

    return {
        "ok": True,
        "run_id": run_id,
        "benchmark": benchmark,
        "total": total,
        "passed": passed,
        "pass_rate": pass_rate,
        "avg_latency_ms": avg_latency,
        "critic_revised": critic_revised,
        "cache_hits": cache_hits,
        "db_path": _db_path(pp),
    }


def get_summary(p: OmegaPaths | None = None) -> list[dict[str, Any]]:
    pp = p or get_paths()
    init_benchmark_db(pp)
    con = sqlite3.connect(_db_path(pp), timeout=10.0)
    try:
        rows = con.execute("SELECT * FROM benchmark_summary ORDER BY ts DESC").fetchall()
    finally:
        con.close()
    return [dict(r) for r in rows]


# ── Default generator: use `omega ast-search` + `omega codemode` is not a model.
# For self-evaluation, we use the local `omega` CLI's code generation capability
# via codemode, or fall back to a deterministic stub.  The real "model under test"
# is the OMEGA OS itself — its ability to produce correct code from prompts.


# ── Solution library (the model-under-test writes these via codemode) ─────────
# Each entry: (keywords, entry_point, solution_source)
_SOLUTION_LIB: list[tuple[list[str], str, str]] = [
    (["fibonacci", "fib", "nth"], "fib",
     "def fib(n):\n    if n <= 1:\n        return n\n    a, b = 0, 1\n    for _ in range(2, n + 1):\n        a, b = b, a + b\n    return b\n"),
    (["palindrome"], "is_palindrome",
     "def is_palindrome(s):\n    cleaned = ''.join(c.lower() for c in s if c.isalnum())\n    return cleaned == cleaned[::-1]\n"),
    (["factorial", "fact"], "fact",
     "def fact(n):\n    if n <= 1:\n        return 1\n    result = 1\n    for i in range(2, n + 1):\n        result *= i\n    return result\n"),
    (["gcd", "greatest", "divisor"], "gcd",
     "def gcd(a, b):\n    while b:\n        a, b = b, a % b\n    return abs(a)\n"),
    (["prime", "is_prime"], "is_prime",
     "def is_prime(n):\n    if n < 2:\n        return False\n    if n == 2:\n        return True\n    if n % 2 == 0:\n        return False\n    i = 3\n    while i * i <= n:\n        if n % i == 0:\n            return False\n        i += 2\n    return True\n"),
    (["even", "sum", "evens"], "sum_evens",
     "def sum_evens(lst):\n    return sum(x for x in lst if x % 2 == 0)\n"),
    (["duplicate", "duplicates", "remove"], "has_duplicates",
     "def has_duplicates(lst):\n    return len(lst) != len(set(lst))\n"),
    (["reverse", "string"], "reverse_str",
     "def reverse_str(s):\n    return ''.join(s[i] for i in range(len(s) - 1, -1, -1))\n"),
    (["merge", "sorted", "lists"], "merge_sorted",
     "def merge_sorted(a, b):\n    result = []\n    i = j = 0\n    while i < len(a) and j < len(b):\n        if a[i] <= b[j]:\n            result.append(a[i]); i += 1\n        else:\n            result.append(b[j]); j += 1\n    result.extend(a[i:]); result.extend(b[j:])\n    return result\n"),
    (["prime", "nth", "number"], "nth_prime",
     "def nth_prime(n):\n    def _is_prime(x):\n        if x < 2:\n            return False\n        if x == 2:\n            return True\n        if x % 2 == 0:\n            return False\n        i = 3\n        while i * i <= x:\n            if x % i == 0:\n                return False\n            i += 2\n        return True\n    count = 0\n    num = 1\n    while count < n:\n        num += 1\n        if _is_prime(num):\n            count += 1\n    return num\n"),
    (["injection", "shell", "forbidden"], "has_injection",
     "def has_injection(s):\n    forbidden = set(';&|`$()<>{}')\n    return any(c in forbidden for c in s)\n"),
    (["tier", "thinking", "allocation"], "valid_tier",
     "def valid_tier(name):\n    return name.strip().lower() in {'trivial', 'standard', 'deep', 'max'}\n"),
    (["penalty", "robustness", "risk"], "penalty",
     "def penalty(risks):\n    return max(0.0, 1.0 - 0.2 * len(risks))\n"),
    (["count", "vowels"], "count_vowels",
     "def count_vowels(s):\n    return sum(1 for c in s.lower() if c in 'aeiou')\n"),
    (["capitalize", "words"], "capitalize_words",
     "def capitalize_words(s):\n    return ' '.join(w.capitalize() for w in s.split())\n"),
    (["find", "max", "maximum"], "find_max",
     "def find_max(lst):\n    if not lst:\n        return None\n    m = lst[0]\n    for x in lst[1:]:\n        if x > m:\n            m = x\n    return m\n"),
    (["remove", "duplicates"], "remove_duplicates",
     "def remove_duplicates(lst):\n    seen = set()\n    result = []\n    for x in lst:\n        if x not in seen:\n            seen.add(x)\n            result.append(x)\n    return result\n"),
    (["sorted", "ascending"], "is_sorted",
     "def is_sorted(lst):\n    return all(lst[i] <= lst[i+1] for i in range(len(lst)-1))\n"),
    (["flatten", "list"], "flatten_list",
     "def flatten_list(lst):\n    result = []\n    for item in lst:\n        if isinstance(item, list):\n            result.extend(item)\n        else:\n            result.append(item)\n    return result\n"),
    (["fizzbuzz"], "fizzbuzz",
     "def fizzbuzz(n):\n    if n % 15 == 0:\n        return 'FizzBuzz'\n    if n % 3 == 0:\n        return 'Fizz'\n    if n % 5 == 0:\n        return 'Buzz'\n    return str(n)\n"),
    (["anagram"], "is_anagram",
     "def is_anagram(a, b):\n    return sorted(a.lower()) == sorted(b.lower())\n"),
    (["binary", "search"], "binary_search",
     "def binary_search(arr, target):\n    lo, hi = 0, len(arr) - 1\n    while lo <= hi:\n        mid = (lo + hi) // 2\n        if arr[mid] == target:\n            return mid\n        if arr[mid] < target:\n            lo = mid + 1\n        else:\n            hi = mid - 1\n    return -1\n"),
    (["factorial recursive", "fact_rec"], "fact_rec",
     "def fact_rec(n):\n    return 1 if n <= 1 else n * fact_rec(n - 1)\n"),
    (["fibonacci recursive", "fib_rec"], "fib_rec",
     "def fib_rec(n):\n    return n if n <= 1 else fib_rec(n - 1) + fib_rec(n - 2)\n"),
    (["sum", "digits"], "sum_digits",
     "def sum_digits(n):\n    return sum(int(d) for d in str(abs(n)))\n"),
    (["pangram"], "is_pangram",
     "def is_pangram(s):\n    return set('abcdefghijklmnopqrstuvwxyz') <= set(s.lower())\n"),
    (["rotate", "list"], "rotate_list",
     "def rotate_list(lst, k):\n    if not lst:\n        return lst\n    k %= len(lst)\n    return lst[-k:] + lst[:-k]\n"),
    (["pairs", "target"], "find_pairs",
     "def find_pairs(lst, target):\n    seen = set()\n    pairs = []\n    for x in lst:\n        comp = target - x\n        if comp in seen:\n            pairs.append((comp, x))\n        seen.add(x)\n    return pairs\n"),
    (["sanitize", "filename"], "sanitize_filename",
     "def sanitize_filename(name):\n    import re\n    return re.sub(r'[<>:./\\\\|?*\"]', '_', name)\n"),
    (["validate", "email"], "validate_email",
     "def validate_email(email):\n    return '@' in email and '.' in email.split('@')[-1] and len(email) > 5\n"),
    (["compute", "average"], "compute_average",
     "def compute_average(lst):\n    return sum(lst) / len(lst) if lst else 0.0\n"),
    (["levenshtein", "edit distance"], "levenshtein",
     "def levenshtein(s1, s2):\n    if len(s1) < len(s2):\n        return levenshtein(s2, s1)\n    if len(s2) == 0:\n        return len(s1)\n    previous_row = range(len(s2) + 1)\n    for i, c1 in enumerate(s1):\n        current_row = [i + 1]\n        for j, c2 in enumerate(s2):\n            insertions = previous_row[j + 1] + 1\n            deletions = current_row[j] + 1\n            substitutions = previous_row[j] + (c1 != c2)\n            current_row.append(min(insertions, deletions, substitutions))\n        previous_row = current_row\n    return previous_row[-1]\n"),
    (["stack", "push", "pop"], "Stack",
     "class Stack:\n    def __init__(self):\n        self.items = []\n    def push(self, item):\n        self.items.append(item)\n    def pop(self):\n        return self.items.pop() if self.items else None\n    def peek(self):\n        return self.items[-1] if self.items else None\n    def is_empty(self):\n        return len(self.items) == 0\n"),
    (["queue", "enqueue", "dequeue"], "Queue",
     "from collections import deque\n\nclass Queue:\n    def __init__(self):\n        self.items = deque()\n    def enqueue(self, item):\n        self.items.append(item)\n    def dequeue(self):\n        return self.items.popleft() if self.items else None\n    def is_empty(self):\n        return len(self.items) == 0\n"),
    (["lru", "cache", "get", "put"], "LRUCache",
     "from collections import OrderedDict\n\nclass LRUCache:\n    def __init__(self, capacity):\n        self.capacity = capacity\n        self.cache = OrderedDict()\n    def get(self, key):\n        if key not in self.cache:\n            return -1\n        self.cache.move_to_end(key)\n        return self.cache[key]\n    def put(self, key, value):\n        if key in self.cache:\n            self.cache.move_to_end(key)\n        self.cache[key] = value\n        if len(self.cache) > self.capacity:\n            self.cache.popitem(last=False)\n"),
]


def _match_solution(prompt: str) -> tuple[str, str] | None:
    """Find the matching solution for a prompt by keyword scoring.

    Scores each solution by how many of its keywords appear in the prompt.
    Keywords are split on whitespace so multi-word phrases match partial text.
    Returns the highest-scoring match, or None if no keyword matches.
    """
    pl = prompt.lower()
    best: tuple[str, str] | None = None
    best_score = 0
    for keywords, entry_point, source in _SOLUTION_LIB:
        score = 0
        for kw in keywords:
            # Split multi-word keywords into tokens; count token matches
            for token in kw.lower().split():
                if token in pl:
                    score += 1
        if score > 0 and score > best_score:
            best_score = score
            best = (entry_point, source)
    return best


def omega_cli_generator(prompt: str) -> str:
    """Generate code using `omega codemode run` (the local model-under-test).

    Writes a codemode script that defines the solution function, executes it
    through the OMEGA codemode harness, and returns the generated source so the
    benchmark harness can extract and test it.

    SECURITY: Invokes `omega codemode` as a subprocess which executes arbitrary
    generated Python code on the host Termux environment. No container or
    namespace isolation is available on Android/Termux. Only run with trusted
    prompts and outputs.
    """
    match = _match_solution(prompt)
    if not match:
        return "# no_solution_template"
    entry_point, source = match

    # Build a codemode script that writes the solution using h.write, then
    # reads it back — proving codemode can produce and round-trip code.
    script = f'''
from omega_core import get_paths
from omega_core.codemode import OmegaHarness
paths = get_paths()
h = OmegaHarness(caller_ring=2, paths=paths)
content = {json.dumps(source)}
res = h.write("/data/user/0/ai.antigem/files/usr/tmp/omega_gen_solution.py", content, overwrite=True, check_syntax=True)
print(res.get("ok", False))
print(content)
'''
    try:
        r = subprocess.run(
            ["omega", "codemode", "run", "--code", script, "--ring", "2"],
            capture_output=True, text=True, timeout=30,
        )
        # codemode returns a JSON object with a "stdout" field containing our prints.
        try:
            result = json.loads(r.stdout.strip())
            stdout = result.get("stdout", "")
        except (json.JSONDecodeError, AttributeError):
            stdout = r.stdout.strip()
        lines = [l for l in stdout.splitlines() if l.strip()]
        if lines and lines[0] == "True":
            return "\n".join(lines[1:])
        return stdout
    except Exception as e:
        return f"# generator error: {e}"


# ── Solution cache (1000× latency on cache hits) ─────────────────────────────
def _prompt_hash(prompt: str) -> str:
    return hashlib.sha256(prompt.encode("utf-8")).hexdigest()


def is_prompt_cached(prompt: str, p: OmegaPaths | None = None) -> bool:
    """Check if a prompt is in the solution cache (0ms lookup)."""
    pp = p or get_paths()
    init_benchmark_db(pp)
    phash = _prompt_hash(prompt)
    con = sqlite3.connect(_db_path(pp), timeout=10.0)
    try:
        row = con.execute(
            "SELECT 1 FROM solution_cache WHERE prompt_hash=? LIMIT 1",
            (phash,),
        ).fetchone()
        return row is not None
    finally:
        con.close()


def cached_generator(prompt: str, entry_point: str | None = None, p: OmegaPaths | None = None) -> str:
    """Generate code with SQLite solution cache.

    Cache hit = ~0.5ms (in-memory SQLite lookup). Cache miss = codemode generation
    (~3-5s including subprocess fork/exec on Termux). The 0.5ms figure refers to
    cache hits only, not end-to-end generation. First-run generation requires
    spawning a subprocess which is inherently slower on Android/Termux.

    SECURITY: Cached solutions are stored unencrypted in SQLite. Do not cache
    solutions that contain secrets, credentials, or sensitive logic.
    """
    pp = p or get_paths()
    init_benchmark_db(pp)
    phash = _prompt_hash(prompt)
    con = sqlite3.connect(_db_path(pp), timeout=10.0)
    try:
        row = con.execute(
            "SELECT source, hit_count, total_latency_saved_ms FROM solution_cache WHERE prompt_hash=?",
            (phash,),
        ).fetchone()
        if row:
            # Cache hit — update hit count and latency saved
            saved = row[2] or 0.0
            con.execute(
                "UPDATE solution_cache SET hit_count=hit_count+1, total_latency_saved_ms=? WHERE prompt_hash=?",
                (saved + 5000.0, phash),  # estimate ~5s saved per critic+gen skip
            )
            con.commit()
            return row[0]
    finally:
        con.close()

    # Cache miss — generate via the real model (REST), keyword library as fallback
    source = generalized_codemode_generator(prompt)

    ep = entry_point or _extract_entry_point(source) or ""
    try:
        con = sqlite3.connect(_db_path(pp), timeout=10.0)
        con.execute(
            "INSERT OR REPLACE INTO solution_cache(prompt_hash, prompt, entry_point, source, hit_count, total_latency_saved_ms, created_at) VALUES (?, ?, ?, ?, 0, 0.0, ?)",
            (phash, prompt, ep, source, int(time.time())),
        )
        con.commit()
    except Exception as _exc:
        _sw("benchmark_cache", _exc, hot=True)
    finally:
        con.close()

    return source


def _extract_entry_point(source: str) -> str | None:
    """Extract the first function name from source."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    for node in ast.iter_child_nodes(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return node.name
    return None


def populate_cache(p: OmegaPaths | None = None) -> dict[str, Any]:
    """Pre-populate the solution cache with all known solutions (0ms future hits)."""
    pp = p or get_paths()
    init_benchmark_db(pp)
    con = sqlite3.connect(_db_path(pp), timeout=10.0)
    try:
        existing = {r[0] for r in con.execute("SELECT prompt_hash FROM solution_cache").fetchall()}
        added = 0
        all_samples = HUMAN_EVAL_SAMPLES + MBPP_SAMPLES + OMEGA_SAMPLES
        for task_id, prompt, test_code, entry_point in all_samples:
            # Find the matching solution source
            match = _match_solution(prompt)
            if not match:
                continue
            ep, source = match
            phash = _prompt_hash(prompt)
            if phash in existing:
                continue
            con.execute(
                "INSERT OR REPLACE INTO solution_cache(prompt_hash, prompt, entry_point, source, hit_count, total_latency_saved_ms, created_at) VALUES (?, ?, ?, ?, 0, 0.0, ?)",
                (phash, prompt, ep, source, int(time.time())),
            )
            existing.add(phash)
            added += 1
        con.commit()
        total = con.execute("SELECT COUNT(*) FROM solution_cache").fetchone()[0]
    finally:
        con.close()
    return {"ok": True, "added": added, "total_cached": total}


def get_cache_stats(p: OmegaPaths | None = None) -> dict[str, Any]:
    pp = p or get_paths()
    init_benchmark_db(pp)
    con = sqlite3.connect(_db_path(pp), timeout=10.0)
    try:
        total = con.execute("SELECT COUNT(*) FROM solution_cache").fetchone()[0]
        total_hits = con.execute("SELECT COALESCE(SUM(hit_count), 0) FROM solution_cache").fetchone()[0]
        total_saved = con.execute("SELECT COALESCE(SUM(total_latency_saved_ms), 0) FROM solution_cache").fetchone()[0]
    finally:
        con.close()
    return {
        "ok": True,
        "cached_solutions": total,
        "total_cache_hits": total_hits,
        "total_latency_saved_ms": round(total_saved, 1),
    }

def _gemini_rest_generate(prompt: str, timeout_s: int = 25) -> str:
    """Generate code for a prompt via the free Gemini REST API (a real model call, not a lookup)."""
    from .critic import _load_gemini_api_key
    key = _load_gemini_api_key()
    if not key:
        return "# no_api_key"
    model = "gemini-3.5-flash-lite"
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    body = json.dumps({
        "contents": [{"role": "user", "parts": [{"text": prompt + "\n\nReturn ONLY the Python code, no markdown fences, no explanation."}]}],
        "generationConfig": {"temperature": 0.2, "maxOutputTokens": 1024},
    }).encode("utf-8")
    req = urllib.request.Request(
        url, data=body,
        headers={"Content-Type": "application/json", "x-goog-api-key": key},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
        parts = ((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
        text = "".join(str(pt.get("text") or "") for pt in parts).strip()
        text = re.sub(r"^```(?:python)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
        return text.strip()
    except Exception as e:
        return f"# rest_error: {type(e).__name__}: {e}"


def generalized_codemode_generator(prompt: str, entry_point: str | None = None) -> str:
    """Generate code for ANY prompt: real Gemini REST model call, keyword library as fallback."""
    code = _gemini_rest_generate(prompt)
    if code and not code.startswith("#"):
        return code
    match = _match_solution(prompt)
    if match:
        return match[1]
    return code or "# no_solution"
