# Security

## Reporting a vulnerability

Please use GitHub's private vulnerability reporting on this repository, not a public issue. Only the
latest release is supported.

## Run it only in isolated environments

The contracts write, replace and delete documents. The runner refuses to start unless:

- the target's collection name starts with the random name generated for this run
- the endpoint, if there is one, is `localhost` or a loopback address with no credentials in the URL
- the storage path, if there is one, is inside this run's temporary directory
- the index is empty
- the adapter's ownership check passes, if it has one. This is repeated before every delete

A refusal is reported as incomplete and exits with 2.

The Qdrant adapter only uses a container that it started itself, from an image pinned by digest, on a
local Docker daemon. It has no option to connect to an existing server.

## What adapter trust cannot guarantee

An adapter is ordinary Python code that runs with your permissions. RAG Mamori does not sandbox it.
The checks above catch mistakes, not malice. They cannot:

- detect an adapter that describes its target incorrectly, or whose `verify_ownership()` returns
  `True` without checking anything
- detect a loopback port that is forwarded to a real service
- stop an adapter from reading files or environment variables, or opening other connections
- prove that an inventory is complete. An adapter that hides chunks can turn a violation into a pass
- notice resources that an adapter creates but does not mention
- remove a secret that the adapter prints or logs itself

The report shows `isolation: declared` when only the adapter's description was checked, and
`verified` when its ownership check also passed. Review an adapter before running it, and give it
credentials that cannot reach production.

## What reports contain

Reports contain check names, counts, document identifiers of the synthetic corpus, dependency
versions and exception class names. They do not contain document text, queries, exception messages,
endpoints or collection names. Notes, options and distribution names come from the adapter and the
command line. They are masked as described below, but do not put secrets in them.

## Credential redaction

Values registered with `env.secrets.add(value)` are removed exactly, wherever they appear in a report.
Text that looks like a credential is masked too: passwords in URLs, `api_key=...`, bearer tokens,
JSON Web Tokens and some vendor key formats. That second step is a safety net and will miss formats
it does not know, and encoded or split values. Register every credential your adapter handles.

The Qdrant API key is random, lasts for one container and is not on any command line. Anyone who can
use your Docker daemon can read it with `docker inspect`.

## Code execution

`--adapter module:factory` imports and runs that module. A replayed report can never choose a module
to import. You have to name it on the command line.

## Dependencies

The core has no runtime dependencies. CI checks the pinned versions of the optional libraries for known
vulnerabilities. One is currently accepted: CVE-2026-137940 in Pillow, which `llama-index-core`
installs. No fixed release existed on 26 December 2026. It affects `ImageMath`, and RAG Mamori never
opens images.

## Cleanup

Hooks, adapters and temporary files are cleaned up after errors, deadlines, Ctrl-C and SIGTERM.
SIGKILL or a crash of the interpreter can leave a `mamori-*` directory in the system's temporary
folder. It holds only synthetic documents.

A Qdrant container left behind this way stops and is removed after 15 minutes. To find or remove
leftovers sooner, first make sure that no other run is active:

```sh
docker ps --all --filter label=io.github.sakib-maho.rag-mamori.owner
docker rm --force CONTAINER_NAME
```
