# pf-svc-common

Shared infrastructure for the PF ecosystem: reusable Make targets, shell helpers,
validation scripts, templates, the reusable Cloud Run deployment workflow, and the API
Gateway route map.

## Overview

| Path | Contents | Consumers |
| --- | --- | --- |
| `make/common.mk`, `make/templates/service.mk` | Shared Make targets and a service Makefile template | `pf-svc-income`, `pf-svc-reference` |
| `scripts/` | `sync_deps.py`, `detect_container_cli.sh`, `local_stack_common.sh`, `write_env_common.sh` | FastAPI services' local tooling |
| `scripts/check_docs.py`, `.github/workflows/docs-check-reusable.yml` | Documentation link and local-reference check | Every PF repository |
| `.github/workflows/deploy-reusable.yml` | Reusable Cloud Run deployment pipeline | `pf-svc-income`, `pf-svc-reference` |
| `gateway/openapi/pf-svc-gateway-proxy.json` | API Gateway OpenAPI route map | API Gateway configuration for `pf-svc-gateway-proxy` |
| `secrets/` | Templates and local-only material (see `secrets/README.md`) | Local development |

`pf-db` does not use this repository. This repository is not a deployable service and
has no HTTP API or database ownership.

## Quick start

Include the shared targets from a service Makefile:

```makefile
APP_PORT := 8002
APP_MODULE := new_service.interfaces.api.main:app

include ../pf-svc-common/make/common.mk
```

Then use the standard targets (`make install`, `make test`, `make check`, `make run`).
Validate this repository with:

```bash
make install
python3 scripts/sync_deps.py
bash -n scripts/*.sh
```

## Contribution workflow

Work on a dedicated branch and merge through a pull request to the protected `main`.
Changes here can affect every consumer at once; see the root
[contribution workflow](https://github.com/mrturo-pf/pf-base/blob/main/AGENTS.md#repository-contribution-workflow) and this repository's
[`AGENTS.md`](AGENTS.md).

## Documentation

- [`AGENTS.md`](AGENTS.md): rules for changing shared infrastructure.
- [`make/README.md`](make/README.md): Make targets and templates.
- [`gateway/README.md`](gateway/README.md): API Gateway route map.
- [`docs/usage.md`](docs/usage.md): contents in detail and usage examples.
- [`docs/maintenance.md`](docs/maintenance.md): add, change, and deprecate checklists.
- [Architecture overview](https://github.com/mrturo-pf/pf-base/blob/main/architecture/README.md).
