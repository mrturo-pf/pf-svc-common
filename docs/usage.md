# Using pf-svc-common

How consuming services use the shared Make targets and scripts.

## Contents

### `make/`

Shared Makefile infrastructure for FastAPI microservices:

- **common.mk** - Shared targets (install, test, lint, check, etc.)
- **templates/** - Makefile templates for new services

**Used by:** pf-svc-income, pf-svc-reference, and future FastAPI services
**NOT used by:** pf-db (different type of repo)

See [make/README.md](../make/README.md) for detailed usage.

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

## Examples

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
