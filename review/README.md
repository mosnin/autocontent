# Marketer review, December 19, 2026

Review the first three batches at application revision 99be783c5b4f3fe9209585fe42360e0ea5d0a575. This review permits no release, purchase, ad delivery or change in production data.

## What a reviewer can test

1. Replay a signed response and a sales review in either order. Check one response per receipt, rejection of a conflicting revision, removal of withdrawn evidence and recomputation of the proposal on a saved competitor view. The permission to share identity and permission to use attribution are separate decisions.
2. Link an existing campaign in the [Meta pilot](../docs/meta_pilot.md). A recorded human decision authorizes one intended change. The durable dispatch record prevents a second POST after a lost reply. Readback checks account, campaign, budget and configured status. A pending result is unresolved and blocks more writes on the account. The scheduled readback job runs independently of daily spend imports.
3. Follow [company research](../docs/market_research.md) in Brief or a paid campaign. Confirm a new user funded lookup shows the call receipt and a later saved view makes no paid call. Compare profile changes and review a hypothesis based only on repeated buyer objections.

## Verification scope

* PostgreSQL 16 applied all 58 migrations, rolled back the last six and reapplied them. 271 focused checks passed with outbound access confined to the local database. This included receipt recovery, changing consent, scoped observation history, API coverage, revenue fixtures and the campaign approval vocabulary.
* The web compiler and lint for the edited web files passed. All 50 web tests passed using node with the tsx loader. The check covers code and test fixtures. No live account or visual browser session was used.
* The full Python run was interrupted during a provider fallback test. One UI wording failure was fixed and the affected suite passed. Five tracing tests passed separately with networking disabled. The full suite remains unverified.
* The companion CRM schema passed a fresh build, an upgrade from its prior schema and an idempotent second application in PGlite with vector and pgcrypto. The CRM suite passed 924 tests with five skipped. The forms application passed 13 focused object and permission tests. No hosted database was modified.

## Reproducible reviews

Use python review/replay.py PATH_TO_FRAMEWORK_PARENT from this checkout. The parent contains architecture-pro with a prepared Python virtual environment, product-pro, agent-core-pro and systems-pro with its local capacity.cjs CLI. No framework implementation is bundled. The runner writes JSON to stdout and exits with status 1 for a hold. The captured results are in results.json.

* Architecture Pro parsed 301 backend and package files. Its baseline on 8fbb28f parsed 294 files. The same 13 dependency cycles existed in both scans. The strict policy remains on hold. Address import cycles separately from live approval.
* Product Pro checked six capabilities with named jobs and evidence for the application revision. These are declared local checks. The product record makes no live verification claim.
* Agent Core Pro generated 84 synthetic cases for permission, receipt confirmation, research and proposed experiments. It evaluated the specification and case coverage only. No model candidate was scored.
* Systems Pro compared 54 synthetic designs. The model assumes seven arrivals per tick and a stress case of 15 at closing. Its selected 12 unit direct path passed 12 validation cases but failed all 12 closing cases. A follow up with a floor of 15 direct units cleared all 12 closing cases. Both replays verified and remain on hold pending a full study. These are simulated units, not measured production throughput. Local recovery workers reuse the same account binding. No credential or provider substitution is implied.

## Release evidence still needed

Collect time and cost receipts from an authorized provider pilot. Verify a real Treg account first, then a read only Meta sync and a single separately approved campaign change. Compare spend and campaign status with the provider. Use measured arrival rates in place of the capacity assumptions. Never retire an uncertain dispatch solely on elapsed time.
