"""Small scenario runner. All checks compare independent expected observations."""
from dataclasses import asdict, dataclass
from typing import Callable
import argparse
import json


@dataclass(frozen=True)
class Check:
    name: str
    expected: int
    actual: int

    @property
    def passed(self) -> bool:
        return self.expected == self.actual


@dataclass(frozen=True)
class Case:
    name: str
    run: Callable[[], list[Check]]


def execute(cases: list[Case]) -> tuple[int, list[dict]]:
    results = []
    for case in cases:
        try:
            checks = case.run()
            if not checks:
                raise ValueError("empty scenario")
            status = "pass" if all(c.passed for c in checks) else "violation"
            results.append({"case": case.name, "status": status,
                            "checks": [{**asdict(c), "passed": c.passed} for c in checks]})
        except Exception as exc:
            # Do not emit underlying exception messages: they may contain data.
            results.append({"case": case.name, "status": "incomplete",
                            "error_type": type(exc).__name__})
    code = 2 if not results or any(r["status"] == "incomplete" for r in results) else (
        1 if any(r["status"] == "violation" for r in results) else 0)
    return code, results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", choices=["control", "mutants", "llamaindex"])
    args = parser.parse_args()
    if args.target == "llamaindex":
        from llama_cases import cases
        suite = cases()
    else:
        from model_cases import cases
        suite = cases(args.target == "mutants")
    code, results = execute(suite)
    print(json.dumps({"target": args.target, "exit_code": code, "results": results},
                     indent=2))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
