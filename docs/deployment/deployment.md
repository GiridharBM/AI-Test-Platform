# AI Test Platform — Container Deployment (M16-B)

## Overview

The M16-B milestone containerizes the whole platform into a single Docker
Compose stack. The production topology is:

```
Browser
   ↓  (http://localhost:5173)          ↓  (http://localhost:8000, direct API/docs)
┌────────────┐   ┌──────────────┐   ┌──────────────┐   ┌───────────────────┐
│ frontend   │   │ backend      │   │ Docker       │   │ testrunner        │
│ nginx/SPA  ├──►│ FastAPI      ├──►│ socket       ├──►│ containers        │
│ 80         │   │ 8000         │   │ /var/run/    │   │ (dynamic, sandbox)│
└────────────┘   └──────────────┘   └──────────────┘   └───────────────────┘
   /api/* → backend:8000    workspace bind (see below)
   /health → backend        host folder ↔ daemon-resolvable container path
   /ready → backend
```

Both services are host-published: **frontend on 5173** (nginx/SPA; `/api`,
`/health`, `/ready` are proxied to `backend:8000` over the compose network)
and **backend on 8000** (direct API + `/docs`). The frontend never assumes
`localhost` for the backend — the proxy targets the compose service name.

## Prerequisites

- **Linux host** with Docker Engine + Compose v2, **or Windows with Docker
  Desktop** (Linux containers). Windows is supported via the Docker Desktop
  path scheme described under [Windows Docker Desktop](#windows-docker-desktop);
  Linux remains the reference setup.
- Docker daemon reachable and healthy (`docker info` succeeds).
- Enough host space for images and the workspace.

## Docker installation

Standard Docker Engine (`docker-ce`) or Docker Desktop. Compose v2 is required
(`docker compose` subcommand). Confirm with:

```bash
docker version
docker compose version     # v2.x+
```

## Docker daemon requirement

The backend drives the sandbox runner (`docker info`, `docker image inspect`,
`docker build`, `docker run`) because test execution happens in dynamic
testrunner containers. The backend must therefore have a working Docker CLI
and socket access inside its container.

## ⚠ Docker socket security warning

The backend container mounts `/var/run/docker.sock`. **Access to the Docker
daemon socket is functionally equivalent to root on the host.** This is an
explicit, accepted M16-B tradeoff: it is how sandboxed test execution works
here. It does **not** provide ordinary container isolation *for callers of the
backend*. Practical consequences:

- Anyone able to reach the backend API can trigger container execution on the
  host daemon (the testrunner sandbox itself stays `--network none`,
  `--read-only`, tmpfs, resource-limited, non-root).
- Do **not** deploy this stack on an untrusted/shared host. Both services
  publish host ports by default (5173/8000), so the API is reachable from the
  host's network; bind the published ports to loopback or firewall them when
  that is not wanted.
- A future hardened deployment (rootless/remote-TLS Docker, external runtime)
  belongs to M16-D; it is explicitly out of scope for this milestone.

## Host workspace requirement

The workspace bind has two sides, configured in `.env` (see `.env.example`):

| Variable | Meaning |
|---|---|
| `ATP_WORKSPACE_HOST_PATH` | Folder on the HOST machine (bind source) |
| `ATP_WORKSPACE_CONTAINER_PATH` | Where it appears inside the backend container (bind target; also exported as `ATP_WORKSPACE_DIR`/`TMPDIR`) |

**The container path must be resolvable by the host Docker daemon**, because
the backend creates temporary directories under it
(`TMPDIR=<container path>/.tmp`) and later passes their absolute paths as
bind-mount sources to the daemon when launching testrunner containers.

### Linux: identical path (default)

```bash
sudo mkdir -p /var/lib/ai-test-platform/workspace
```

With defaults unset, compose binds
`/var/lib/ai-test-platform/workspace` to the identical container path — the
host daemon resolves the nested `-v` sources natively. A **named Docker
volume cannot satisfy this requirement** — use the bind mount.

### Windows (Docker Desktop): daemon-view path

Docker Desktop shows host drive `D:` to the daemon as
`/run/desktop/mnt/host/d/…`. Point the bind at the repo workspace and use
that daemon view as the container path (already set in this repo's `.env`;
note the machine-specific absolute path):

```
ATP_WORKSPACE_HOST_PATH='D:\Projects\AI Test Platform\backend\workspace'
ATP_WORKSPACE_CONTAINER_PATH=/run/desktop/mnt/host/d/Projects/AI Test Platform/backend/workspace
```

The container path is not an arbitrary alias: the daemon must be able to
resolve it for the nested testrunner binds, and the forward slashes above are
required (the value is a Linux path *inside* the VM). With this scheme,
uploads and artifacts live on the Windows filesystem and survive container
recreation.

The backend container entrypoint creates the workspace + `.tmp` and chowns
them to the app user (UID 1000) on startup, so the bind need not exist
beforehand, but creating it operationally documents intent.

## Docker GID setup

The backend application runs **non-root** (UID 1000). To let it use the
mounted Docker socket, Compose adds the *socket group's* numeric GID as a
supplementary group, substituted from `ATP_DOCKER_GID` (compose default `0`).

- **Docker Desktop (Windows/macOS):** the socket in the VM is `root:root 0660`
  → set `ATP_DOCKER_GID=0` (already the default; this repo's `.env` sets it).
- **Linux host:** obtain the real GID and set it in `.env`:

```bash
getent group docker | cut -d: -f3
# or
stat -c '%g' /var/run/docker.sock
```

```
ATP_DOCKER_GID=<your-host-gid>
```

If the Docker socket's group differs (e.g. a custom Docker group), use that
GID. If `/ready` reports the Docker probe failing, this is the first thing to
check.

## Environment configuration

Copy `.env.example` to `.env` and adjust. Only the variables that matter for
the container deployment:

| Variable | Default | Meaning |
|---|---|---|
| `ATP_WORKSPACE_HOST_PATH` | `/var/lib/ai-test-platform/workspace` | Workspace bind source on the host |
| `ATP_WORKSPACE_CONTAINER_PATH` | `/var/lib/ai-test-platform/workspace` | Daemon-resolvable container path (see above) |
| `ATP_DOCKER_GID` | `0` | Socket group GID (`0` on Docker Desktop; discover on Linux) |
| `ATP_BACKEND_HOST` | `0.0.0.0` | In-container listen address |
| `ATP_BACKEND_PORT` | `8000` | In-container backend port (host publish defaults to `8000:8000`; override with `ATP_BACKEND_HOST_PORT`) |
| `ATP_TESTRUNNER_IMAGE` | `ai-test-platform-testrunner` | Must match the compose testrunner image |
| `ATP_AUTO_REPAIR_MAX_ROUNDS` | `20` | Repair rounds per pipeline run (1–50; M16-A config layer) |
| `ATP_REPAIR_MAX_ATTEMPTS` | `3` | Candidates validated per repair round (1–10; the whole slice is validated, then the largest compatible batch is re-validated) |
| `ATP_PIPELINE_STUCK_TIMEOUT_SECONDS` | `1800` | M16-A pipeline recovery timeout |

Host ports default to frontend `5173:80` and backend `8000:8000`. Override them
with `ATP_FRONTEND_HOST_PORT` / `ATP_BACKEND_HOST_PORT` when a port is already in
use (for example `ATP_BACKEND_HOST_PORT=8011 docker compose up -d`). The backend
does **not** load `.env` itself; uvicorn is launched with the values from the
compose `environment` block.

## Testrunner image build

The sandbox testrunner image is built **before** the backend starts, into the
shared daemon, using the frozen `docker/Dockerfile.testrunner` (unchanged from
M16-A — pinned `python:3.12.14-slim`, `pytest==9.1.1`, `coverage==7.16.1`).

```bash
docker compose --profile testrunner build testrunner
```

The `testrunner` service is build-only (`profiles: ["testrunner"]`,
`restart: "no"`); a normal `up` never starts it. If it was ever missing at
runtime, the backend's existing fallback (`runner.py _ensure_image`) can build
it from `/app/docker/Dockerfile.testrunner`, which the backend image contains.

## Compose config validation

```bash
docker compose config
```

This validates the merged configuration (including `.env` substitution)
without building or starting anything.

## Startup

```bash
# Optional: reset platform state (container-scoped).
docker compose down

# Build everything in order (testrunner first).
docker compose --profile testrunner build testrunner backend frontend

# Start the stack.
docker compose up -d

# Status.
docker compose ps
```

The frontend depends on the backend becoming `healthy` (its healthcheck is the
backend's `/ready`), so nginx only joins once the workspace and Docker runtime
are actually working.

## Shutdown / restart

```bash
docker compose down        # stop + remove containers (workspace bind untouched)
docker compose down -v     # DANGER: also removes named volumes; the workspace
                           # bind is NOT affected but state resets anyway
docker compose restart backend    # restart one service
```

Since the pipeline state lives on the bind-mounted workspace, projects,
`.meta` artifacts, and generated tests survive restarts and `down`/`up`.

## Persistence

Persistent state = the host bind directory
`/var/lib/ai-test-platform/workspace` (identical path inside the container).
Neither images nor containers hold workspace state. Nothing else is persisted.

## Health / readiness

- `GET /health` — liveness; always OK while the backend process is up.
- `GET /ready` — readiness gate: workspace exists & writable **and** the
  Docker runtime responds (`docker info`). Returns 503 until ready. This is
  what the backend container healthcheck and the compose dependency ordering
  use.

Both are proxied through nginx at the frontend port and are also served
directly by the published backend port:
`http://localhost:5173/health` (proxied) and `http://localhost:8000/health`
(direct).

## from-path exclusion (M16-B security boundary)

`POST /api/projects/from-path` registers an existing filesystem directory for
read-only profiling. Inside the backend container, paths such as `/app`,
`/tmp`, or `/etc` **do exist** and would otherwise be registerable by an
unauthenticated caller reaching the frontend — enabling metadata/enumeration
of the backend container filesystem and (via repair) writes to writable dirs.

The production nginx config therefore **excludes the route before the generic
`/api/` proxy** (`frontend/nginx.conf`):

```nginx
location ~ ^/api/projects/from-path/?$ {
    return 404;
}
```

Consequences:

- **The containerized deployment does not expose from-path** — both
  `/api/projects/from-path` and `/api/projects/from-path/` return 404 at the
  proxy.
- **The frontend never calls this endpoint** (verified: no call sites).
- **Bare-metal/local development is unchanged** — the endpoint still exists in
  the backend and is reachable in direct (non-nginx) setups.
- Future access-control / directory-allowlist work belongs to **M16-D**.

## Troubleshooting

| Symptom | Likely cause / fix |
|---|---|
| `/ready` 503, Docker probe failing | `ATP_DOCKER_GID` wrong — Docker Desktop: `0`; Linux: `stat -c '%g' /var/run/docker.sock`; confirm socket mounted |
| Backend `unhealthy` on first up | Backend still init-ing (first start also chowns the workspace); wait for `start_period`. If it stays unhealthy, `docker compose logs backend` |
| Execution errors on `-v` mounts | `ATP_WORKSPACE_CONTAINER_PATH` is not daemon-resolvable (Linux must be the identical path; Windows must be the `/run/desktop/mnt/host/...` form), or `TMPDIR` not under the workspace |
| `docker: permission denied` | Backend process group lacks the socket GID — verify `group_add` + `.env` |
| Port conflict on 5173/8000 | Set `ATP_FRONTEND_HOST_PORT` / `ATP_BACKEND_HOST_PORT`, or stop the conflicting process (e.g. a local dev server) |
| Container `docker build` fallback slow | Pre-build the testrunner image (see above) |

## Windows Docker Desktop

Windows is supported via Docker Desktop (Linux containers, WSL2 engine):

- **Workspace:** host `D:\...\backend\workspace` bound to its daemon view
  `/run/desktop/mnt/host/d/...\backend/workspace` — see
  [Host workspace requirement](#host-workspace-requirement). This keeps
  uploads/artifacts on the Windows filesystem (not inside the VM) and lets the
  daemon resolve the backend's nested testrunner binds.
- **Socket GID:** `ATP_DOCKER_GID=0` (socket is `root:root 0660` in the VM).
- **First start** chowns the bind-mounted workspace (`chown -R`) which on
  Windows bind mounts takes a few seconds; the backend healthcheck
  `start_period` covers this.
- The Docker CLI inside the backend talks to the mounted socket exactly as on
  Linux (Docker-out-of-Docker); dynamic testrunner containers run as siblings
  on the Docker Desktop daemon.

## Linux primary target

The recommended deployment is a Linux host with Docker Engine. All documented
commands assume Linux-style paths and permissions.

## Single-worker limitation

The stack runs **exactly one uvicorn worker**. The backend uses in-process
per-project locks and runs the pipeline inline during requests; multiple
workers would break concurrency guarantees. Horizontal scaling is out of scope
for M16-B.

## Repair crash recovery

Multi-file repair approval (M11, Phase 5G) writes a durable transaction journal
at `workspace/<id>/.meta/repair_transaction.json` after all replacements are
staged and before the first one lands. If the backend is killed mid-application
(crash, `docker compose restart`, or a dev `--reload` restart), the next
approval or pipeline **Resume** reconciles the journal:

- files still matching the recorded original are completed from the journal;
- files matching neither the recorded original nor the recorded replacement
  (external edits) abort recovery — no file is overwritten and the conflicts
  are named in the failure reason;
- if every file is already replaced, only final validation is re-run (the
  patch is never applied twice);
- a corrupt or incomplete journal is refused (HTTP 409) and preserved for
  inspection.

The journal is removed only after the outcome is durably recorded in
`.meta/repair.json`. There is **no cross-file atomicity**: each replacement is
individually atomic (temp file + `os.replace`), but a crash leaves the file set
partially applied until reconciliation. Recovery assumes the documented
single-worker, single-process deployment; multiple backend processes against
one workspace are unsupported. In local development, avoid restarting uvicorn
(`--reload`) while an approval request is in flight; if it happens, recovery
handles it on the next approval or Resume.

## Known security boundary

- Docker socket in the backend container = host-root-equivalent Docker
  control (see the warning above). Intended for a trusted single-host alpha
  deployment.
- No authentication, no TLS, no CORS redesign in this milestone.
- The sandbox flags of the dynamic testrunner containers are unchanged:
  `--network none`, `--read-only`, `--tmpfs /tmp:size=64m`, memory/CPU limits,
  non-root runner, list-based subprocess (no shell).