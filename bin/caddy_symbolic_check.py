#!/usr/bin/env python3
"""Symbolic (Z3) checks over the Caddy policy manifest's path/redirect model.

Proves:
- explicit path rules per host are disjoint (no ambiguous path/upstream),
- every path starting with "/" is covered by the policy partition,
- every explicit path rule is satisfiable,
- redirect Location = target + URI can never change the allowed target host.

Requires the test-only `z3-solver` package (installed in CI, not on the edge host).
"""

from __future__ import annotations

import json
import sys
import urllib.parse
from pathlib import Path

try:
    import z3
except ImportError:
    print("Caddy symbolic check FAILED: python package z3-solver is required", file=sys.stderr)
    sys.exit(2)

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_POLICY = ROOT / "caddy-policy.json"


def rule_formula(rule, path):
    patterns = rule.get("match")
    if not patterns:
        return z3.BoolVal(True)
    terms = []
    for pattern in patterns:
        if pattern == "*":
            return z3.BoolVal(True)
        if pattern.endswith("/*"):
            terms.append(z3.PrefixOf(pattern[:-1], path))
        else:
            terms.append(path == z3.StringVal(pattern))
    return z3.Or(*terms)


def model_path(solver):
    model = solver.model()
    path = model.eval(z3.String("p"), model_completion=True)
    return str(path)


def solve_unsat(solver, path_var, path_constraint, condition, label, errors):
    solver.push()
    solver.add(path_constraint(path_var))
    solver.add(condition(path_var))
    result = solver.check()
    if result == z3.unsat:
        solver.pop()
        return
    counterexample = model_path(solver) if result == z3.sat else f"z3 {result}"
    errors.append(f"{label}: counterexample {counterexample!r}")
    solver.pop()


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--policy", default=str(DEFAULT_POLICY))
    args = parser.parse_args()

    policy = json.loads(Path(args.policy).read_text())
    hosts = policy["hosts"]
    errors = []
    proved_partitions = 0
    proved_redirects = 0
    explicit_rule_count = 0

    path_var = z3.String("p")
    path_constraint = lambda p: z3.PrefixOf("/", p)  # noqa: E731

    for host, entry in sorted(hosts.items()):
        kind = entry.get("kind")
        if kind == "proxy":
            rules = entry.get("paths") or [{"upstreams": entry.get("upstreams", [])}]
            if not isinstance(rules, list) or not rules:
                errors.append(f"{host}: no path rules")
                continue
            explicit = [r for r in rules if r.get("match")]
            catchall = [r for r in rules if not r.get("match")]
            if len(catchall) != 1:
                errors.append(f"{host}: expected exactly one catch-all path rule, got {len(catchall)}")
                continue
            if rules[-1].get("match"):
                errors.append(f"{host}: catch-all path rule must be last")
            explicit_rule_count += len(explicit)

            formulas = [rule_formula(rule, path_var) for rule in explicit]
            catchall_formula = rule_formula(catchall[0], path_var)

            # Every path starting with "/" is covered by explicit rules or catch-all.
            def uncovered(p, formulas=formulas, catchall_formula=catchall_formula):
                return z3.Not(z3.Or(*(formulas + [catchall_formula])))

            solve_unsat(z3.Solver(), path_var, path_constraint, uncovered,
                        f"{host}: coverage hole", errors)

            # Explicit rules must be pairwise disjoint: no path maps ambiguously.
            for i in range(len(explicit)):
                for j in range(i + 1, len(explicit)):
                    def overlap(p, i=i, j=j):
                        return z3.And(formulas[i], formulas[j])

                    solve_unsat(z3.Solver(), path_var, path_constraint, overlap,
                                f"{host}: overlapping path rules {explicit[i].get('match')} / {explicit[j].get('match')}",
                                errors)

            # Every explicit rule must match at least one real path.
            for rule, formula in zip(explicit, formulas):
                solver = z3.Solver()
                solver.add(path_constraint(path_var), formula)
                if solver.check() != z3.sat:
                    errors.append(f"{host}: unreachable path rule {rule.get('match')}")

            proved_partitions += 1

        elif kind == "redirect":
            target = entry.get("target")
            parsed = urllib.parse.urlparse(target)
            allowed_host = parsed.netloc
            if allowed_host not in hosts:
                errors.append(f"{host}: redirect target host {allowed_host!r} is not a policy host")
                continue
            uri = z3.String("u")
            # Location = target + URI; prove it always starts with https://<allowed_host>/
            required_prefix = z3.StringVal(f"https://{allowed_host}/")
            location = z3.Concat(z3.StringVal(target), uri)

            def bad_location(u, required_prefix=required_prefix, location=location):
                return z3.Not(z3.PrefixOf(required_prefix, location))

            solver = z3.Solver()
            solver.add(z3.PrefixOf("/", uri))
            solver.add(bad_location(uri))
            result = solver.check()
            if result == z3.unsat:
                proved_redirects += 1
            elif result == z3.sat:
                model = solver.model()
                val = model.eval(uri, model_completion=True)
                errors.append(f"{host}: redirect target escape via URI {str(val)!r}")
            else:
                errors.append(f"{host}: redirect proof returned {result}")

    if errors:
        print("Caddy symbolic check FAILED:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1
    print(f"Caddy symbolic OK: {proved_partitions} path partitions proved "
          f"({explicit_rule_count} explicit rules disjoint/covered), "
          f"{proved_redirects} redirect URI-injection proofs")
    return 0


if __name__ == "__main__":
    sys.exit(main())
