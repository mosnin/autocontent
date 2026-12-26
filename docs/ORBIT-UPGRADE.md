# Release the Admetos draft receiver

This release joins the existing Marketer web app and API. Orbit sends a reviewed draft through the organization's Admetos gateway. A Marketer launch is a separate decision. Treat the deployment as two releases with a database change first. A successful web build cannot establish API or database readiness.

## 1. Record the starting point

Use the intended Modal workspace, Neon project and branch, deployment revision, Vercel project and Admetos organization. Keep the current web and API deployment IDs in the change record. Inventory the existing jobs and linked provider accounts. Keep handoff producers paused until the smoke test. A normal Modal release also updates the app's existing scheduled functions.

The production API reported 17 applied migrations and none pending on 26 December 2026. That was the count in its own release. The count alone cannot identify the files, database or branch. The receiver branch contains 55 migrations through `0056_campaign_requests`. There are two 0026 files, and another branch may add 0052 and 0053. Use actual identifiers.

1. Take a recovery point using the database provider and record its identifier. Verify an isolated restore with the data owner. Keep the application out of the restored branch. Do not run providers there.
2. Review the pending SQL against the exact deployed revision. Retain the existing database owner, pool settings, rollback window and credential store. Keep the direct and pooled DSNs on the same approved project and branch.
3. Check named Modal secrets, the domain and callback URLs. Use separate credentials and origins for each environment. Never paste values into tickets, shell history or browser configuration.

## 2. Configure the managed release

Register `https://www.marketer.sh/.well-known/admetos-app.json` through the Admetos operator workflow. The issuer is `https://admetos.si`. Marketer uses its own confidential web client, separate from Orbit and the organization gateway. The audience is `urn:admetos:app:marketer`. The browser requests `openid profile email org:read`.

| Setting | Where it goes | Purpose |
| --- | --- | --- |
| `ADMETOS_REQUIRED=true` | Modal `marketer-extra` and Vercel | Require Admetos sign-in. An incomplete managed configuration prevents startup or build |
| `ADMETOS_ISSUER`, `ADMETOS_CLIENT_ID`, `ADMETOS_CLIENT_SECRET` | Same private settings on both surfaces | Configure the Marketer registration. Never use a public prefix for the client secret |
| `MARKETER_WEB_ORIGIN`, `MARKETER_APP_URL` | Modal | Canonical web origin, normally `https://www.marketer.sh` |
| `NEXT_PUBLIC_SITE_URL` | Vercel | Same canonical web origin used in redirect URIs |
| `MARKETER_API_BASE_URL` | Vercel at build and runtime | Plain HTTPS origin of the API. Leave `NEXT_PUBLIC_API_BASE_URL` empty or set it to the identical origin |
| `MARKETER_DATABASE_URL`, `MARKETER_DATABASE_DIRECT_URL` | Modal `marketer-database` | Runtime pool and direct migration connection. A transaction pool uses `MARKETER_DB_STATEMENT_CACHE_SIZE=0` |
| `MARKETER_ALLOW_UNBILLED_USAGE=false` | Modal `marketer-extra` | Refuse unbilled provider usage. A draft pilot can leave billing off. Preserve the existing approved billing configuration for a paid service |
| `ADMETOS_EVENTS_URL`, `ADMETOS_WEBHOOK_SECRET_KEY` | Modal `marketer-extra` | Configure the existing event bus and verification path for organizations using events. Follow [the environment guide](ENVIRONMENT.md) for webhook registration and related services |

Keep all seven named Modal secret containers available to this app. The legacy `marketer-clerk` container can hold a non-sensitive inert setting in a managed deployment. No Clerk credentials are needed for managed sign-in. Leave the old values in the rollback deployment's private environment until cutover is verified.

Register `/api/auth/admetos/callback`, the post-logout root and `/api/auth/admetos/backchannel-logout` at the canonical origin. Verify the actual user-to-organization link in an isolated organization. A personal session is distinct from an agent grant. Confirm every agent's scopes, gateway audience, app installation and account resolution before enabling writes.

## 3. Rehearse on disposable data

Use the project's installed Python dependencies and a local Docker daemon. The rehearsal refuses a remote Docker context. It never accepts a database URL and never connects to the hosted service. It starts a random-password database on a loopback port, restores a custom-format backup into a second empty database, upgrades both, compares every original field in nine tables, repeats the upgrade and removes the container.

```bash
docker pull postgres:17-alpine
python -m scripts.rehearse_orbit_upgrade --tenants 1000
```

For a byte comparison with the 17-migration source snapshot, supply `--legacy-dir` pointing at the extracted `db/migrations` directory from `a6a9e6b214c3e37bb9ff3e16e1414dc2f3fe9a01`. The script runs the repository's local SQL only. One verified run used PostgreSQL 17.12, 1,000 synthetic users, 10,005 historical rows, 17 initial migrations and 38 additional ones on each database. It preserved every original value and created no content campaigns or receipts. These results do not verify a live backup or predict lock time on a larger database.

## 4. Inspect before writing

Run from the reviewed release root. The `orbit_readiness` function has no schedule. It uses read-only PostgreSQL transactions and does not invoke the Yoyo backend, access customer rows, run DDL, query providers or print credentials.

```bash
modal run modal_app.py::orbit_readiness
```

The local equivalent is `python -m scripts.orbit_readiness`. It exits with status 1 while any local check is incomplete. Review the report before proceeding.

- `compatible` must be true. Require zero unknown or mismatched migration records and inspect every pending name. Resolve extra migrations against the correct branch. Never delete history to make a check pass.
- `catalogs_match` compares database and schema names, catalog identifiers, history and the receipt shape. Check both Neon endpoints in the control plane as well. Two independent database copies can share names and identifiers.
- Yoyo tracks migration IDs. The stored identity hashes do not attest to SQL file contents. Compare the source snapshot separately.
- The release checks the mount for forward files and rollback partners, including `0056`. A past image containing only Python sources can omit SQL. A partial bundle blocks the migration runner before it connects.
- `receipt_schema` and `runtime_table_grants` normally become true after migration. They cover the retry key, uniqueness, foreign keys, column types and common runtime grants. They cannot establish row-level behavior, external credentials or app installation.
- `managed_sign_in_configured`, `https_web_origin` and `spending_guarded` must be true before enabling managed access. Provider preflight may still require keys for other product functions. Review those checks independently.

## 5. Cut over and observe

After a verified restore, schema review and an approved change window, run the migration once. Repeat the read-only check and require zero pending migrations and `local_checks_passed=true`. Stop on any error. Deploy the API, then build and promote the web release with its matching API and Admetos credentials.

```bash
modal run modal_app.py::apply_migrations
modal run modal_app.py::orbit_readiness
modal deploy modal_app.py
```

1. Confirm API `/healthz/deep` returns 200, a reachable database, a valid Admetos signing key set and zero pending migrations. An unsigned MCP initialize request to `/api/mcp` should reach the handler and return 401 on the web origin. A 404 means the route is unavailable.
2. Sign in through Admetos, select the intended organization, open Campaigns and sign out. Confirm callback and back-channel logout registrations. Test denial under a different organization and a read-only principal with approved fixtures.
3. Follow [the receiver protocol](ORBIT.md) in an isolated workspace. Submit a single approved fixture and replay its ID. Confirm one draft, one creation event and one receipt, then verify a changed payload conflicts.
4. Search by Orbit decision ID, open the draft, review budget and enabled lanes, then cancel. Confirm the draft stays a draft. Never start a live campaign as a connectivity test.
5. Observe gateway approvals, 401, 409 and 5xx rates, API latency, database locks, pending events and delivery acknowledgements. Record release IDs, redacted trace IDs, test time, verifier and outcome. Keep tokens, audiences containing private data, email addresses and campaign text out of operational logs.

## 6. Recovery

Pause producers. Preserve the forward schema and receipts while delivery reconciliation is pending. Identify outstanding approvals and match their original account, agent, request ID and draft before permitting retries. Return to compatible application releases only. Verify the original authentication mode on both surfaces. Rolling application code back does not reverse database changes. Restore a verified snapshot on an isolated branch for investigation if data diverges. Obtain the data owner's decision before replacing a live database or discarding writes. The `0056` rollback drops retry history and cannot be used while a retry may still arrive.
