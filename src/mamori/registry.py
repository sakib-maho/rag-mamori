"""Maps adapter names given on the command line to factories."""

from __future__ import annotations

import sys
from collections.abc import Callable, Mapping
from importlib import import_module

from mamori.adapters import AdapterFactory
from mamori.integrations import qdrant_server, reference


class ConfigurationError(Exception):
    """A problem the user can fix. The message is safe to print."""


def _reference(options: Mapping[str, str]) -> AdapterFactory:
    _reject_unknown(options, set())
    return reference.factory()


def _reference_faulty(options: Mapping[str, str]) -> AdapterFactory:
    _reject_unknown(options, {"defects"})
    names = options.get("defects")
    if names is None:
        return reference.factory(reference.FAULTY_PROFILE)
    try:
        return reference.factory({reference.Defect(name) for name in names.split(",")})
    except ValueError:
        known = ", ".join(reference.Defect)
        raise ConfigurationError(f"option defects accepts: {known}") from None


def _pipeline_options(options: Mapping[str, str]) -> tuple[str, bool]:
    _reject_unknown(options, {"strategy", "reuse-pipeline"})
    strategy = options.get("strategy", "upserts")
    reuse = options.get("reuse-pipeline", "false")
    if strategy not in {"upserts", "duplicates_only"} or reuse not in {"true", "false"}:
        raise ConfigurationError(
            "options are strategy=upserts|duplicates_only and reuse-pipeline=true|false"
        )
    return strategy, reuse == "true"


def _llamaindex(options: Mapping[str, str]) -> AdapterFactory:
    strategy, reuse = _pipeline_options(options)
    module = _import_extra("llamaindex", {"llama_index"})
    factory: AdapterFactory = module.factory(strategy=strategy, reuse_pipeline=reuse)
    return factory


def _qdrant(options: Mapping[str, str]) -> AdapterFactory:
    strategy, reuse = _pipeline_options(options)
    module = _import_extra("qdrant", {"llama_index", "qdrant_client"})
    try:
        qdrant_server.check_docker()
    except qdrant_server.DockerUnavailable as exc:
        raise ConfigurationError(f"qdrant needs Docker: {exc}") from None
    factory: AdapterFactory = module.factory(strategy=strategy, reuse_pipeline=reuse)
    return factory


def _langchain(options: Mapping[str, str]) -> AdapterFactory:
    _reject_unknown(options, {"batch-size"})
    size = options.get("batch-size", "100")
    if not (size.isascii() and size.isdigit() and 1 <= int(size) <= 1000):
        raise ConfigurationError("option batch-size must be between 1 and 1000")
    module = _import_extra("langchain", {"langchain_core"})
    factory: AdapterFactory = module.factory(batch_size=int(size))
    return factory


BUILTIN: dict[str, Callable[[Mapping[str, str]], AdapterFactory]] = {
    "reference": _reference,
    "reference-faulty": _reference_faulty,
    "llamaindex": _llamaindex,
    "langchain": _langchain,
    "qdrant": _qdrant,
}


def resolve(name: str, options: Mapping[str, str]) -> AdapterFactory:
    """Return a built-in adapter, or import ``module:factory``.

    Importing runs code, so callers must only pass names the user typed, never names from a file.
    """
    if name in BUILTIN:
        return BUILTIN[name](options)
    module_name, separator, attribute = name.partition(":")
    if not separator:
        raise ConfigurationError(f"unknown adapter; use {', '.join(BUILTIN)} or module:factory")
    _reject_unknown(options, set())
    if "" not in sys.path:
        sys.path.insert(0, "")
    try:
        factory: AdapterFactory = getattr(import_module(module_name), attribute)
    except Exception as exc:
        raise ConfigurationError(f"cannot load adapter ({type(exc).__name__})") from None
    if not callable(factory):
        raise ConfigurationError("the adapter factory is not callable")
    return factory


def _reject_unknown(options: Mapping[str, str], known: set[str]) -> None:
    if set(options) - known:
        accepted = ", ".join(sorted(known)) or "no options"
        raise ConfigurationError(f"unknown option; this adapter accepts {accepted}")


def _import_extra(extra: str, packages: set[str]):  # type: ignore[no-untyped-def]
    try:
        return import_module(f"mamori.integrations.{extra}")
    except ModuleNotFoundError as exc:
        if exc.name is None or exc.name.partition(".")[0] not in packages:
            raise
        raise ConfigurationError(f"install the extra: pip install 'rag-mamori[{extra}]'") from None
