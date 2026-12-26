"""Command line interface.

Exit codes: 0 all mandatory checks passed, 1 confirmed violation, 2 incomplete verification.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import signal
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from mamori import __version__
from mamori.adapters import AdapterFactory
from mamori.faults import Boundary
from mamori.models import RunReport, Status, exit_code
from mamori.policy import ConsistencyPolicy, ReplacementGuarantee
from mamori.redaction import Redactor
from mamori.registry import BUILTIN, ConfigurationError, resolve
from mamori.reports import ReportError, load_recording, to_json, to_junit
from mamori.runner import DEFAULT_DEADLINE, run_suite
from mamori.scenarios import CORE_SCENARIOS, ScenarioId, ScenarioSpec

INCOMPLETE = exit_code(Status.INCOMPLETE)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "replay":
            return _replay(args)
        if args.command == "demo":
            adapter = "reference" if args.profile == "healthy" else "reference-faulty"
            options: dict[str, str] = {}
            specs = [ScenarioSpec(scenario) for scenario in _selected(args)]
        else:
            adapter, options, specs = args.adapter, dict(args.option), _specs(args)
        report = _execute(adapter, options, specs, args.deadline)
        _write(report, args)
        _summarise(report)
        return exit_code(report.status)
    except (ConfigurationError, ReportError) as exc:
        print(f"mamori: {exc}", file=sys.stderr)
    except OSError as exc:
        print(f"mamori: cannot access a file ({type(exc).__name__})", file=sys.stderr)
    except (KeyboardInterrupt, asyncio.CancelledError):
        print("mamori: interrupted, verification is incomplete", file=sys.stderr)
    except Exception as exc:
        # Python's default exit code for a crash is 1, which here would claim a violation.
        name = Redactor().error_type(exc)
        print(f"mamori: internal error ({name}), verification is incomplete", file=sys.stderr)
    return INCOMPLETE


def _specs(args: argparse.Namespace) -> list[ScenarioSpec]:
    policy = ConsistencyPolicy(ReplacementGuarantee(args.policy), args.strict_isolation)
    return [
        ScenarioSpec(
            scenario,
            Boundary(args.boundary),
            args.occurrence,
            args.retries,
            args.top_k,
            policy,
        )
        for scenario in _selected(args)
    ]


def _selected(args: argparse.Namespace) -> list[ScenarioId]:
    if not args.scenario:
        return list(CORE_SCENARIOS)
    if "all" in args.scenario:
        return list(ScenarioId)
    return [ScenarioId(name) for name in dict.fromkeys(args.scenario)]


def _replay(args: argparse.Namespace) -> int:
    recording = load_recording(Path(args.report).read_text(encoding="utf-8"))
    adapter = args.adapter or recording.adapter
    if args.adapter is None and adapter not in BUILTIN:
        raise ConfigurationError(
            "the report names a custom adapter; confirm it with --adapter module:factory"
        )
    options = recording.options if adapter == recording.adapter else {}
    report = _execute(adapter, options, recording.specs, args.deadline)
    _write(report, args)
    _summarise(report)
    for name, version in report.dependencies.items():
        recorded = recording.dependencies.get(name, "none")
        if recorded != version:
            print(f"replay: {name} was {recorded}, now {version}")
    same = tuple(result.status for result in report.results) == recording.statuses
    print("replay: same outcome as recorded" if same else "replay: outcome differs from recording")
    return exit_code(report.status)


def _execute(
    adapter: str, options: Mapping[str, str], specs: Sequence[ScenarioSpec], deadline: float
) -> RunReport:
    factory = resolve(adapter, options)
    return asyncio.run(_cancellable(adapter, factory, specs, options, deadline))


async def _cancellable(
    adapter: str,
    factory: AdapterFactory,
    specs: Sequence[ScenarioSpec],
    options: Mapping[str, str],
    deadline: float,
) -> RunReport:
    """Turn SIGTERM into cancellation so that temporary storage is still removed."""
    loop = asyncio.get_running_loop()
    loop.set_exception_handler(_report_background_error)
    task = asyncio.current_task()
    if task is not None:
        with contextlib.suppress(NotImplementedError, RuntimeError, ValueError):
            loop.add_signal_handler(signal.SIGTERM, task.cancel)
    return await run_suite(adapter, factory, specs, options=options, deadline=deadline)


def _report_background_error(_: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
    """Asyncio would print the message and traceback, which may contain credentials."""
    error = context.get("exception")
    name = Redactor().error_type(error) if isinstance(error, BaseException) else "unknown"
    print(f"mamori: error in a background task ({name})", file=sys.stderr)


def _write(report: RunReport, args: argparse.Namespace) -> None:
    if args.json:
        Path(args.json).write_text(to_json(report), encoding="utf-8")
    if args.junit:
        Path(args.junit).write_text(to_junit(report), encoding="utf-8")


def _summarise(report: RunReport) -> None:
    versions = ", ".join(f"{name} {version}" for name, version in report.dependencies.items())
    print(f"adapter {report.adapter} ({versions})")
    print(f"isolation {report.isolation}")
    if report.versions_verified is False:
        print("note: these dependency versions are not in the adapter's verified list")
    for result in report.results:
        print(f"{result.status.upper():<10} {result.scenario}: {result.title}")
        for reason in result.incomplete_reasons:
            detail = f" ({reason.detail})" if reason.detail else ""
            print(f"    incomplete  {reason.code}{detail}")
        for check in result.checks:
            if check.status is not Status.PASS:
                level = check.status if check.mandatory else f"advisory {check.status}"
                print(
                    f"    {level}  {check.phase} {check.layer}/{check.name}: "
                    f"expected {check.expected}, observed {check.observed}"
                )
    print(f"result: {report.status} (exit {exit_code(report.status)})")


def _positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def _positive_seconds(value: str) -> float:
    number = float(value)
    if not 0 < number < float("inf"):
        raise argparse.ArgumentTypeError("must be a positive number of seconds")
    return number


def _option(value: str) -> tuple[str, str]:
    name, separator, setting = value.partition("=")
    if not separator:
        raise argparse.ArgumentTypeError("must look like name=value")
    return name, setting


def _add_scenario_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--scenario",
        action="append",
        choices=[*(s.value for s in ScenarioId), "all"],
        help="contract to run, repeatable, or all (default: the three core contracts)",
    )


def _parser() -> argparse.ArgumentParser:
    output = argparse.ArgumentParser(add_help=False)
    output.add_argument("--json", metavar="PATH", help="write a JSON report")
    output.add_argument("--junit", metavar="PATH", help="write a JUnit XML report")
    output.add_argument(
        "--deadline",
        type=_positive_seconds,
        default=DEFAULT_DEADLINE,
        metavar="SECONDS",
        help="time limit for each scenario (default: %(default)s)",
    )

    parser = argparse.ArgumentParser(
        prog="mamori",
        description="Deterministic lifecycle resilience tests for RAG ingestion pipelines.",
        epilog="Exit codes: 0 passed, 1 violation, 2 incomplete. Incomplete takes precedence.",
    )
    parser.add_argument("--version", action="version", version=f"mamori {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    demo = commands.add_parser("demo", parents=[output], help="run the built-in reference system")
    demo.add_argument("--profile", choices=["healthy", "faulty"], required=True)
    _add_scenario_option(demo)

    run = commands.add_parser("run", parents=[output], help="run contracts against an adapter")
    run.add_argument(
        "--adapter",
        default="reference",
        metavar="NAME",
        help=f"{', '.join(BUILTIN)} or module:factory (default: %(default)s)",
    )
    run.add_argument(
        "--option",
        action="append",
        type=_option,
        default=[],
        metavar="NAME=VALUE",
        help="adapter option, repeatable",
    )
    _add_scenario_option(run)
    run.add_argument(
        "--boundary",
        choices=[b.value for b in Boundary],
        default=Boundary.EMBED.value,
        help="where the fault is injected (default: %(default)s)",
    )
    run.add_argument("--occurrence", type=_positive_int, default=1, help="which hit triggers it")
    run.add_argument("--retries", type=_positive_int, default=2, help="ingests after a failure")
    run.add_argument("--top-k", type=_positive_int, default=5, help="search depth")
    run.add_argument(
        "--policy",
        choices=[p.value for p in ReplacementGuarantee],
        default=ReplacementGuarantee.KEEP_PREVIOUS.value,
        help="what the system promises during a failed update (default: %(default)s)",
    )
    run.add_argument(
        "--strict-isolation",
        action="store_true",
        help="chunks left by a failed operation are a violation instead of an advisory",
    )

    replay = commands.add_parser("replay", parents=[output], help="re-run a JSON report")
    replay.add_argument("report", metavar="REPORT")
    replay.add_argument(
        "--adapter", metavar="NAME", help="adapter to use; required for custom adapters"
    )
    return parser
