"""Run every contract at every fault boundary against one disposable Qdrant server.

"mamori run --adapter qdrant" starts a server for each scenario. This is faster when there are many.
Each scenario still gets its own collection. Needs the "qdrant" extra, Docker and the pinned image.

    python qdrant_shared_server.py
"""

import asyncio

from mamori.faults import Boundary
from mamori.integrations.qdrant import factory
from mamori.integrations.qdrant_server import check_docker, start_server
from mamori.runner import run_scenario
from mamori.scenarios import ScenarioId, ScenarioSpec


async def main() -> None:
    check_docker()
    async with start_server() as server:
        for boundary in Boundary:
            for scenario in ScenarioId:
                spec = ScenarioSpec(scenario, boundary=boundary)
                result = await run_scenario(factory(server=server), spec)
                print(f"{boundary:14} {scenario:26} {result.status}")


if __name__ == "__main__":
    asyncio.run(main())
