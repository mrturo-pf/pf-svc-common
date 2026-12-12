# PF API Gateway facade

This directory contains the reviewed OpenAPI inputs for the GCP API Gateway proof of
concept.

## Current gateway

```text
https://pf-svc-88uq0qjn.uc.gateway.dev
```

The facade routes `/reference/*`, `/income/*`, and user business `/user/*` paths through
`pf-svc-gateway-proxy` to the corresponding Cloud Run service. The user service's
`/internal/v1/identity/introspect` endpoint is deliberately absent from the gateway route
map and is callable only by the proxy runtime identity. Direct Cloud Run URLs remain
rollback paths.

## Current proof of concept

`openapi/pf-svc-gateway-proxy.json` defines the active gateway routes and backend configuration:

```text
GET /health
GET /reference/monetary-units
GET /income/payroll
GET /user/workspaces
POST /user/workspaces
POST /user/me/deactivate
```

The approved migration config uses the generated `gateway.dev` hostname and keeps the
proxy liveness operation (`GET /health`) keyless. Backend health (`/reference/health`,
`/income/health`) is deliberately not exposed through the gateway; private backends use
native Cloud Run startup and liveness probes on `/health`, configured in
`deploy-reusable.yml`. The `/user/*` business operations are protected by the
`identity_platform` security definition (Identity Platform JWT validated by API Gateway);
income and reference operations are forwarded to `pf-svc-gateway-proxy`, which revalidates
the user token and rejects unauthenticated requests (`USER_CONTEXT_REQUIRED=true`). The
gateway API key was retired and is no longer part of the route map. Direct Cloud Run URLs
remain IAM-protected rollback paths.

The backend service account used by API Gateway must have only the required
`roles/run.invoker` permissions. The proxy runtime service account receives `roles/run.invoker`
on `pf-svc-user` for both business forwarding and private introspection; API Gateway never
receives access to the user service directly. Do not add API keys, credentials, or tokens to
this repository. The gateway configuration sets an explicit backend `deadline` on every
operation: 60 seconds, and 300 seconds for `POST /reference/sync`. Without it API Gateway
applies its short default (about 15 seconds), and with scale-to-zero the first request after
an idle period starts the proxy and the backend in sequence (up to roughly 30 seconds), so it
returned `504` even though both services answered `200`. Keep the deadline in every
operation when regenerating the route map. It is not authorization to lock down direct Cloud
Run invocation without the corresponding IAM and rollback evidence.

## Cost and rollout

The gateway is intended for `us-central1`, matching the Cloud Run services. Confirm
current API Gateway pricing, shared billing-account free-tier usage, and egress before
expanding the facade. The OpenAPI 2.0 `x-google-backend.deadline` is explicitly set (see
above). Keep the proof of concept bounded until routing, IAM, response headers,
request correlation, and rollback are evidenced.
