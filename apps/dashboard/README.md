# TaskRail dashboard

The web interface of TaskRail: React, TypeScript, Vite, Tailwind, TanStack Query, React Flow and
Recharts. Dialogs are built on Radix, with small components of the project's own in the style of
shadcn/ui. Using the dashboard is described in the [main README](../../README.md#dashboard).

## Development

Needs Node 22.22 or newer (CI and the image use Node 24) and a running TaskRail API.

```bash
npm ci
npm run dev          # http://127.0.0.1:5173, forwards /api and /health
```

The API is expected at `http://127.0.0.1:8000`; set `TASKRAIL_API_URL` to use another one. Sign in
with an API key ([how to create one](../../README.md#quick-start)). The key is exchanged for a cookie
that scripts cannot read; nothing about it is stored by the application.

```bash
npm run lint         # ESLint and Prettier
npm run typecheck
npm test             # Vitest, against a stand-in for the API
npm run build
```

`src/api/schema.d.ts` is generated from `openapi.json`, which a Python test keeps equal to the API's
document. After a change to the API:

```bash
(cd ../.. && PYTHONPATH=.:tests uv run python tests/unit/test_dashboard_contract.py)
npm run api:types
```

## Browser tests

They run against the Compose stack with `api`, `worker`, `maintenance` and `dashboard` up and at
least two workers. They create jobs, workflows and schedules in it, stop and start the API container
and kill one worker, so do not point them at anything you need.

```bash
export TASKRAIL_API_KEY=trk_...   # the key of an administrator
npx playwright install chromium   # or set PLAYWRIGHT_CHANNEL=chrome to use an installed Chrome
npm run e2e
```

For a custom stack, set `DASHBOARD_URL` and `COMPOSE_PROJECT_NAME` together. The outage and worker
recovery tests check that the Compose project publishes the dashboard at that URL before touching a
container. `npm run screenshots` captures the main pages of a disposable stack filled with
synthetic fixtures by `deploy/dashboard_demo.py`; the pictures in `docs/images/` were taken the same way.

On Linux with user network namespaces, `ip` and `socat`, use `sh e2e/run-isolated.sh` to keep Chromium
off the host's network namespace. The browser reaches the disposable loopback ingress through a
local relay, and container restarts do not change its network interfaces. Set
`TASKRAIL_BROWSER_EXECUTABLE` to use an installed Chrome with this runner.

To test a [public deployment](../../docs/operations/deployment.md) through its ingress with a certificate
that no authority signed, also set `DASHBOARD_SELF_SIGNED=true` and `NODE_EXTRA_CA_CERTS` to the
certificate.

## Layout

| Path                          | Contents                                                   |
| ----------------------------- | ---------------------------------------------------------- |
| `src/api/`                    | Requests, what a failed request means, queries and actions |
| `src/session/`                | Signing in and out, and what a role is offered             |
| `src/live/`                   | The event stream and the connection state                  |
| `src/features/`               | One folder for each part of the dashboard                  |
| `src/components/`, `src/lib/` | Shared interface parts and pure functions                  |
| `e2e/`                        | Browser tests                                              |
| `nginx.conf.template`         | Serving, security headers and forwarding to the API        |

The build writes the licenses of the bundled packages to `dist/.vite/license.md`, which the image
serves with the application.
