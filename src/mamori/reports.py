"""Versioned JSON and JUnit XML reports.

Reports contain no timestamps or random identifiers, so the same run gives the same bytes.
"""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from dataclasses import asdict, dataclass

from mamori.models import RunReport, Status, exit_code
from mamori.scenarios import ScenarioSpec, build_schedule

SCHEMA_VERSION = "1.0"


class ReportError(ValueError):
    """The report cannot be replayed. The message never quotes the file."""


def to_json(report: RunReport) -> str:
    data = {
        "schema_version": SCHEMA_VERSION,
        "status": report.status,
        "exit_code": exit_code(report.status),
        **asdict(report),
    }
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def to_junit(report: RunReport) -> str:
    root = ET.Element("testsuites", name="rag-mamori")
    totals = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
    for result in report.results:
        suite = ET.SubElement(root, "testsuite", name=f"{report.adapter}.{result.scenario}")
        properties = ET.SubElement(suite, "properties")
        for name, value in {
            "schema_version": SCHEMA_VERSION,
            "status": result.status,
            "isolation": report.isolation,
            "spec": _compact(result.spec),
            "schedule": _compact(result.schedule),
            "faults": _compact([asdict(fault) for fault in result.faults]),
            "operations": _compact([asdict(operation) for operation in result.operations]),
            **{f"dependency.{name}": version for name, version in report.dependencies.items()},
            **{f"environment.{name}": value for name, value in report.environment.items()},
        }.items():
            ET.SubElement(properties, "property", name=name, value=value)
        counts = dict.fromkeys(totals, 0)
        classname = f"mamori.{report.adapter}.{result.scenario}"
        for check in result.checks:
            counts["tests"] += 1
            case = ET.SubElement(
                suite,
                "testcase",
                classname=classname,
                name=f"{check.phase} {check.layer}/{check.name}",
            )
            message = f"expected {check.expected}, observed {check.observed}"
            if check.status is Status.PASS:
                continue
            if not check.mandatory:
                counts["skipped"] += 1
                ET.SubElement(case, "skipped", message=f"advisory {check.status}: {message}")
            elif check.status is Status.VIOLATION:
                counts["failures"] += 1
                ET.SubElement(case, "failure", type="violation", message=message)
            else:
                counts["errors"] += 1
                ET.SubElement(case, "error", type="incomplete", message=message)
        for reason in result.incomplete_reasons:
            counts["tests"] += 1
            counts["errors"] += 1
            case = ET.SubElement(suite, "testcase", classname=classname, name=reason.code)
            message = reason.code if reason.detail is None else f"{reason.code}: {reason.detail}"
            ET.SubElement(case, "error", type="incomplete", message=message)
        for name, count in counts.items():
            suite.set(name, str(count))
            totals[name] += count
    for name, count in totals.items():
        root.set(name, str(count))
    ET.indent(root)
    return ET.tostring(root, encoding="unicode", xml_declaration=True) + "\n"


@dataclass(frozen=True)
class Recording:
    adapter: str
    options: dict[str, str]
    specs: tuple[ScenarioSpec, ...]
    statuses: tuple[str, ...]
    dependencies: dict[str, str]


def load_recording(text: str) -> Recording:
    """Read a JSON report and check that this version can rebuild its exact schedules."""
    try:
        data = json.loads(text)
        if data["schema_version"] != SCHEMA_VERSION:
            raise ReportError("unsupported report schema version")
        specs = []
        for result in data["results"]:
            spec = ScenarioSpec.from_dict(result["spec"])
            schedule = [action.to_dict() for action in build_schedule(spec)]
            if json.loads(json.dumps(schedule)) != result["schedule"]:
                raise ReportError("the recorded schedule differs from the one its spec produces")
            specs.append(spec)
        if not specs:
            raise ReportError("the report contains no scenarios")
        adapter = data["adapter"]
        if not isinstance(adapter, str):
            raise ReportError("invalid adapter")
        return Recording(
            adapter=adapter,
            options=_strings(data["options"]),
            specs=tuple(specs),
            statuses=tuple(str(result["status"]) for result in data["results"]),
            dependencies=_strings(data["dependencies"]),
        )
    except ReportError:
        raise
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise ReportError("not a valid RAG Mamori report") from None


def _strings(value: object) -> dict[str, str]:
    if not isinstance(value, Mapping) or not all(isinstance(v, str) for v in value.values()):
        raise ReportError("not a valid RAG Mamori report")
    return dict(value)


def _compact(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
