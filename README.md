# Minerva

Stateless MCP service for compiling Lean 4 snapshots. The spec is issue #2;
domain vocabulary is in `GLOSSARY.md` and the decisions in `docs/adr/`.

## Running the bare-toolchain environment

```bash
python -m pytest                 # test suite (no Mathlib needed)
MINERVA_TOKEN=<token> minerva    # serve on 127.0.0.1:8000/mcp
```

`MINERVA_LEAN_BIN` selects the `lean` binary (default `lean` on `PATH`),
`MINERVA_CACHE_DIR` the shared build cache, and `MINERVA_MAX_*` the limits
reported by `environment()`.

## Sandbox guarantees

Every build gets a fresh temporary workspace that is removed when the build
ends, whether it succeeded, failed, timed out or was cancelled. Compiler
processes run in their own process group, and the driver SIGKILLs the whole
group at the wall-clock deadline. `MINERVA_SANDBOX_BACKEND` selects `auto`
(default), `linux` or `portable`; `auto` picks the strongest backend the host
supports.

| backend | network | compiler uid | filesystem view | cgroup limits |
| --- | --- | --- | --- | --- |
| `portable` (macOS / development) | host network | server's uid | read/write host | none |
| `linux` + `bwrap` | empty netns | `nobody` (user netns) | read-only host, workspace writable | when available |
| `linux` + `unshare --net` | empty netns | `nobody` via `setpriv` (as root) | read/write host | when available |
| `linux`, neither tool | host network | `nobody` (as root) | read/write host | when available |

The cgroup column is capability-probed at startup. A writable cgroup v2
hierarchy (for example a systemd-delegated `/sys/fs/cgroup/minerva`) gives each
build its own group with `cpu.max` set to one core, `memory.max` set to
`MINERVA_MAX_BUILD_MEMORY_BYTES`, and `pids.max` set to 512; the compiler joins
the group before `exec`, so every descendant inherits the limits. Without that
hierarchy, `RLIMIT_AS` / `RLIMIT_CPU` remain the fallback (macOS rejects
`RLIMIT_AS`). `SandboxFactory.capabilities()` reports the flags the selected
backend actually enforces, and the network / non-root / cgroup tests are
skipped when the host cannot provide them.

A `linux` backend without `bwrap` or `unshare` still runs, with the weaker
guarantees in the table; deployments that need network isolation should ensure
one of them is installed.

## Environment identity

`environment()` reports exactly one immutable environment: the Lean toolchain
plus the preset packages declared in a JSON manifest. The checked-in default is
`minerva/application/environment/preset-packages.json` (the bare toolchain);
`MINERVA_ENVIRONMENT_MANIFEST` points at a different file.

Manifest shape:

```json
{
  "toolchain": {"name": "lean", "module_roots": ["Init", "Std", "Lean", "Lake"]},
  "packages": [
    {"name": "mathlib", "version": "v4.36.0", "module_roots": ["Mathlib"]}
  ]
}
```

`environment_id` is the SHA-256 of the canonical JSON of the probed Lean
toolchain version and, for every package, its name, version and module roots.
Changing the toolchain version or any manifest entry changes the id, and every
build result echoes the same id.

At startup every declared module root is probed under
`$(lean --print-prefix)/lib/lean` (a top-level `X.olean` or `X/` directory). A
declared root that is not installed aborts startup, and only declared roots are
importable, so the manifest — not whatever happens to exist on disk — defines
the environment.

## Upgrade and retention

A process serves one environment, but the shared olean cache keeps the trees of
every environment that has run there. At startup the server reclaims each
non-current environment tree whose newest modification is older than
`MINERVA_ENVIRONMENT_RETENTION_DAYS` (default 7). The reclamation is idempotent and
never removes the served environment.

Client manifests stay valid across an upgrade: source hashes are
environment-independent, so a build under the new environment neither
re-uploads source nor reuses stale oleans — the new `environment_id` is a cache
miss and the modules recompile.

## Full Mathlib environment

`environments/` contains the production artifact. Build it from the repository
root:

```bash
docker build -f environments/Dockerfile -t minerva:mathlib .
docker run --rm -p 8000:8000 -e MINERVA_TOKEN=<token> minerva:mathlib
```

What the pieces do:

1. `environments/mathlib.json` is the preset manifest. It declares Mathlib's
   module root; keep its `version` equal to the Mathlib tag you build.
2. `environments/build-mathlib-environment.sh` clones Mathlib at `MATHLIB_REF`
   (default `v4.36.0`), runs `lake exe cache get`, builds it, copies the oleans
   into `$(lean --print-prefix)/lib/lean`, and smoke-checks `import Mathlib`.
   Run it directly on a host with the matching toolchain if you are not using
   Docker: `environments/build-mathlib-environment.sh /opt/mathlib`.
3. `environments/Dockerfile` starts from `leanprover/lean4:v4.36.0`, runs the
   build script, installs Minerva into a venv, and sets
   `MINERVA_ENVIRONMENT_MANIFEST=/opt/minerva/environments/mathlib.json`.

Discovery is the same as on any host: the server reads the manifest, probes the
declared roots under the Lean prefix, and derives `environment_id` from the
toolchain version plus the manifest. Mount a persistent volume at
`/var/cache/minerva` to keep the shared olean cache across containers.

The Mathlib smoke test is deselected by default. Against a host or image with
the environment installed:

```bash
MINERVA_MATHLIB_SMOKE=1 \
MINERVA_ENVIRONMENT_MANIFEST=environments/mathlib.json \
pytest -m mathlib tests/test_mathlib_environment.py
```
