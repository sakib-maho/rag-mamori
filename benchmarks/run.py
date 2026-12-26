"""Measures what RAG Mamori itself costs to run: time per scenario and peak memory.

    python benchmarks/run.py --output benchmarks/results/my-machine.json
    python benchmarks/run.py --group synthetic

The groups must not be compared as if they measured the same thing:

  synthetic          the SQLite reference fixture. Says nothing about any real system.
  in-memory-library  real LlamaIndex and LangChain code with in-memory stores. No I/O.
  real-database      real LlamaIndex code and a real Qdrant server in Docker on loopback.

None of them measures how fast a library or database ingests documents. The corpus is a few
sentences, and scenarios spend their time on injected faults and readback.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import platform
import resource
import statistics
import subprocess
import sys
import tracemalloc
from importlib import metadata
from pathlib import Path
from time import perf_counter
from typing import Any

from mamori import __version__
from mamori.models import Status
from mamori.registry import resolve
from mamori.runner import run_scenario
from mamori.scenarios import ScenarioId, ScenarioSpec

GROUPS = {
    "synthetic": ("reference",),
    "in-memory-library": ("llamaindex", "langchain"),
    "real-database": ("qdrant",),
}
PACKAGES = (
    "llama-index-core",
    "langchain-core",
    "llama-index-vector-stores-qdrant",
    "qdrant-client",
)


def peak_rss_mib() -> float:
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak / (1024 * 1024 if sys.platform == "darwin" else 1024)


def summary(seconds: list[float]) -> dict[str, float]:
    milliseconds = sorted(value * 1000 for value in seconds)
    return {
        "median_ms": round(statistics.median(milliseconds), 2),
        "p95_ms": round(milliseconds[math.ceil(0.95 * len(milliseconds)) - 1], 2),
        "min_ms": round(milliseconds[0], 2),
        "max_ms": round(milliseconds[-1], 2),
    }


async def measure(adapter: str, repeat: int) -> dict[str, Any]:
    result: dict[str, Any] = {"scenarios": {}}
    if adapter != "qdrant":
        await measure_scenarios(resolve(adapter, {}), repeat, result)
        return result

    from mamori.integrations.qdrant import factory
    from mamori.integrations.qdrant_server import VERSION, start_server

    startup, removal = [], []
    for _ in range(5):
        begin = perf_counter()
        async with start_server():
            startup.append(perf_counter() - begin)
            begin = perf_counter()
        removal.append(perf_counter() - begin)
    result["qdrant_server"] = VERSION
    result["container_start"] = summary(startup)
    result["container_removal"] = summary(removal)
    # One server for all scenarios, so that container time is not counted as scenario time.
    async with start_server() as server:
        await measure_scenarios(factory(server=server), repeat, result)
        result["server_memory"] = (
            subprocess.run(  # noqa: ASYNC221, S603
                ["docker", "stats", "--no-stream", "--format", "{{.MemUsage}}", server.name],  # noqa: S607
                capture_output=True,
                check=True,
                text=True,
            )
            .stdout.split("/")[0]
            .strip()
        )
    return result


async def measure_scenarios(factory: Any, repeat: int, result: dict[str, Any]) -> None:
    result["rss_before_first_scenario_mib"] = round(peak_rss_mib(), 1)
    for scenario in ScenarioId:
        spec = ScenarioSpec(scenario)
        warm_up = await run_scenario(factory, spec)
        if warm_up.status is Status.INCOMPLETE:
            raise SystemExit(f"{scenario} was incomplete, so its timing would be meaningless")
        seconds = []
        for _ in range(repeat):
            begin = perf_counter()
            await run_scenario(factory, spec)
            seconds.append(perf_counter() - begin)
        result["scenarios"][scenario.value] = {"status": warm_up.status, **summary(seconds)}
    result["peak_rss_mib"] = round(peak_rss_mib(), 1)
    # tracemalloc slows everything down, so it runs after the timing is finished.
    for scenario in ScenarioId:
        tracemalloc.start()
        await run_scenario(factory, ScenarioSpec(scenario))
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        result["scenarios"][scenario.value]["python_peak_kib"] = round(peak / 1024, 1)


def installed() -> dict[str, str]:
    versions = {"rag-mamori": __version__}
    for name in PACKAGES:
        try:
            versions[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            continue
    return versions


def table(data: dict[str, Any]) -> str:
    lines = [
        "| Group | Adapter | Scenario | Median ms | p95 ms | Python peak KiB |",
        "|---|---|---|---:|---:|---:|",
    ]
    for adapter in data["adapters"]:
        lines += [
            f"| {adapter['group']} | {adapter['adapter']} | `{name}` "
            f"| {row['median_ms']} | {row['p95_ms']} | {row['python_peak_kib']} |"
            for name, row in adapter["scenarios"].items()
        ]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--group", choices=GROUPS, action="append", help="default: all")
    parser.add_argument("--repeat", type=int, default=30)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--child", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error("--repeat must be at least 1")
    if args.child:
        print(json.dumps(asyncio.run(measure(args.child, args.repeat))))
        return

    adapters = []
    for group in args.group or GROUPS:
        for adapter in GROUPS[group]:
            # A new process for each adapter, because peak memory never goes down.
            output = subprocess.run(  # noqa: S603
                [sys.executable, __file__, "--child", adapter, "--repeat", str(args.repeat)],
                check=True,
                stdout=subprocess.PIPE,
                text=True,
            ).stdout
            adapters.append({"group": group, "adapter": adapter, **json.loads(output)})
    data = {
        "repeat": args.repeat,
        "machine": platform.machine(),
        "system": f"{platform.system()} {platform.release()}",
        "python": platform.python_version(),
        "versions": installed(),
        "adapters": adapters,
    }
    if args.output:
        args.output.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print(table(data))


if __name__ == "__main__":
    main()
