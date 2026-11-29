# pf-svc-common - Shared Infrastructure for PF Ecosystem

This repository contains shared infrastructure, scripts, and configurations used across all PF microservices.

## Overview

pf-svc-common provides reusable Make targets, validation scripts, and templates for FastAPI microservices in the PF ecosystem.

**Services using pf-svc-common:**
- [pf-svc-income](https://github.com/mrturo-pf/pf-svc-income) - Chilean payroll microservice
- [pf-svc-reference](https://github.com/mrturo-pf/pf-svc-reference) - Financial reference data microservice
- Future services...

**NOT used by:**
- [pf-db](https://github.com/mrturo-pf/pf-db) - Database repository (different type)

## Directory Structure

```
pf-svc-common/
├── README.md                      # This file
├── make/
│   ├── common.mk                  # Shared Make targets for FastAPI services
│   ├── README.md                  # Usage guide for common.mk
│   └── templates/
│       └── service.mk             # Template Makefile for new services
├── scripts/                       # Shared utility scripts
│   ├── sync_deps.py               # Validate dependency sync across services
│   ├── detect_container_cli.sh    # Detect docker/nerdctl CLI to check container status
│   ├── local_stack_common.sh      # Shared helpers for each service's scripts/local_stack.sh
│   └── write_env_common.sh        # Shared helpers for each service's scripts/write_env.sh
└── (future additions as needed)
```

## What Goes Here?

### `make/`

Shared Makefile infrastructure for FastAPI microservices:

- **common.mk** - Shared targets (install, test, lint, check, etc.)
- **templates/** - Makefile templates for new services

**Used by:** pf-svc-income, pf-svc-reference, and future FastAPI services
**NOT used by:** pf-db (different type of repo)

See [make/README.md](make/README.md) for detailed usage.

### `scripts/`

Shared utility scripts used across multiple repositories:

- **sync_deps.py** - Validates that core dependencies are synchronized
- **detect_container_cli.sh** - Detects which CLI (`docker`, `nerdctl`, or the
  nerdctl embedded in Rancher Desktop) can see whether a container is running;
  exposes `container_is_running`, sourced by `local_stack_common.sh`
- **local_stack_common.sh** - Shared helpers (`pf_log`, `pf_require_db_container`,
  `pf_ensure_venv`, `pf_print_startup_banner`) for each service's own
  `scripts/local_stack.sh` (the script behind `make local-up`)
- **write_env_common.sh** - Shared helper (`pf_corporate_tooling_env_block`) for
  each service's own `scripts/write_env.sh`

**Usage:**
```bash
python scripts/sync_deps.py

# Sourced, not run directly, from a service's own scripts/local_stack.sh:
source ../pf-svc-common/scripts/local_stack_common.sh
```

### Future Additions

As the ecosystem grows, consider adding:

```
common/
├── docker/                    # Shared Dockerfile templates
│   └── fastapi.Dockerfile
├── configs/                   # Shared configuration files
│   ├── ruff.toml              # Shared ruff config
│   └── pytest.ini             # Shared pytest config
├── workflows/                 # Shared GitHub Actions workflows
│   └── deploy.yml
├── schemas/                   # Shared data schemas
│   └── api_response.json
└── docs/                      # Shared documentation templates
    └── API_TEMPLATE.md
```

## Usage Examples

### Using common.mk in a New Service

1. Create your service Makefile:

```makefile
# pf-new-service/Makefile

APP_PORT := 8002
APP_MODULE := new_service.interfaces.api.main:app

include ../pf-svc-common/make/common.mk

.PHONY: env-write
env-write:
    # Service-specific .env generation
```

2. Run standard commands:

```bash
make install      # Create venv, install deps
make test         # Run tests
make check        # Run all quality gates
make run          # Start service on port 8002
```

### Creating a New Service from Template

```bash
# 1. Copy template
mkdir pf-new-service
cp make/templates/service.mk pf-new-service/Makefile

# 2. Customize
cd pf-new-service
# Edit Makefile: set APP_PORT, APP_MODULE, etc.

# 3. Initialize
make install
make env-write
```

### Running Shared Scripts

```bash
# Validate dependency synchronization
python scripts/sync_deps.py

# Add to CI (.github/workflows/test.yml)
- name: Check dependency sync
  run: python scripts/sync_deps.py
```

## Design Principles

1. **DRY (Don't Repeat Yourself)** - Common logic in one place
2. **Opt-in** - Services include only what they need
3. **Overrideable** - Services can customize any target
4. **Well-documented** - Clear usage guides and examples
5. **Versioned** - Changes tracked via git history
6. **Cloud cost is always the priority** - the shared `deploy-reusable.yml` pipeline
   (consumed by pf-svc-reference and pf-svc-income) must default every infra knob to the cheapest
   viable option: scale-to-zero (`--min-instances=0`), free scanning (Trivy) over paid
   Artifact Registry scanning, on-demand jobs over always-on services. Any change here
   affects cost for every consuming service at once - evaluate the cost delta first.

## Test-driven development

Use TDD for behavioral changes to shared infrastructure. Define executable tests or validation checks before implementation, especially for shared Make targets and scripts. Use ATDD or contract tests for behavior consumed by multiple repositories, and verify every affected service. Use BDD scenarios only when they clarify shared business behavior.

Documentation-only, formatting-only, and mechanical refactor changes do not require new tests, but all applicable validation commands must still run.

## Legacy rollback compatibility

The reusable workflows retain explicit `pf-svc-income` branches only for the
HIST-007 rollback window. `pf-svc-income` is the active service identity and
uses `PF_SVC_API_KEY`; the legacy `PF_SVC_API_KEY` path must not be
used for new deployments. Remove those legacy branches after the rollback
window is closed and its evidence is recorded.

## Maintenance Guidelines

### Adding New Shared Infrastructure

1. **Evaluate necessity:** Will 3+ repos benefit?
2. **Document well:** Update this README + specific README
3. **Test with existing services:** Ensure no breakage
4. **Announce:** Notify team of new shared resource

### Modifying Existing Infrastructure

1. **Check impact:** Which services use this?
2. **Backward compatibility:** Avoid breaking changes if possible
3. **Update documentation:** Keep READMEs current
4. **Test thoroughly:** Run checks on all affected services
5. **Communicate:** Announce breaking changes

### Deprecating Infrastructure

1. **Announce deprecation:** Give advance notice
2. **Provide migration path:** Document how to update
3. **Set deadline:** Allow time for migration
4. **Remove cleanly:** Delete files, update docs

## Contributing

When adding new shared infrastructure:

1. Create a feature branch
2. Add files to appropriate `common/` subdirectory
3. Update this README
4. Test with at least one existing service
5. Submit PR with clear description of benefit

## Questions?

- **Make targets not working?** Check [make/README.md](make/README.md)
- **Script errors?** Check script documentation in `scripts/`
- **New infrastructure needed?** Open an issue to discuss

## See Also

- [ARCHITECTURE.md](https://github.com/mrturo-pf/pf-base/blob/main/architecture/README.md) - Ecosystem overview
- [make/README.md](make/README.md) - Makefile usage guide
- Service-specific READMEs in each repository
