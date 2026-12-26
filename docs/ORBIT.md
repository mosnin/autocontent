# Accept a reviewed Orbit draft

An Orbit workspace owner approves the public campaign name, objective and proposed USD budget. The objective includes a decision ID for the reviewer. For a managed delivery the assigned agent uses one organization's Admetos gateway, its existing Orbit grant and its Marketer grant. Use manual export if your organization has no connected runner. Marketer accepts a draft. Starting it, generating content or posting still requires the usual permissions and spending controls.

## Deploy

Read the [database rehearsal and Admetos release procedure](ORBIT-UPGRADE.md) first. Check the restored branch and review the read-only migration plan before making changes.

1. Apply migration `0056_campaign_requests.sql` to the same database the API uses. The new table is empty at install. It stores account, request ID, hash, campaign ID and creation time. Creation and the existing Admetos campaign event share one transaction.
2. Deploy the API with its existing account, organization, session, signing, billing and approval configuration. Confirm the API exposes the hosted MCP endpoint. A healthy `GET /healthz` alone cannot confirm it. A credential-free MCP initialize POST should require authentication. A missing route means the API release is incomplete.
3. In the web service set `MARKETER_API_BASE_URL` to the HTTPS API origin. If the public override `NEXT_PUBLIC_API_BASE_URL` exists, ensure it names that same API. The server reads these settings for sign-in, the UI proxy and rewrites. The server-only value is not copied into public variables. Rebuild the web service after changing the origin.
4. Configure `ADMETOS_REQUIRED=true`, `ADMETOS_ISSUER`, `ADMETOS_CLIENT_ID` and `ADMETOS_CLIENT_SECRET` in the web and the corresponding private API configuration. Confirm the registered callback, logout and canonical `https://www.marketer.sh` URLs match the manifest. Install Marketer and Orbit for the same organization and grant the intended agent read and write scopes. Agent access requires an unambiguous Marketer account in the organization.
5. Through that gateway describe `marketer_create_campaign` and `marketer_list_campaigns`. Verify that both advertise `request_id`, and that `marketer_get_campaign` accepts `campaign_id`. Confirm draft creation against a disposable workspace. Verify the expected author, budget, draft status and event count. Do not start a campaign during a release check.

## Protocol

The optional `request_id` is a fresh UUID for one approved delivery. Clients without this field retain their existing behavior. Supply it in the create body for `POST /api/v1/campaigns`, or as a `create_campaign` argument. Look it up through `GET /api/v1/campaigns?request_id=<uuid>` or `list_campaigns`. The response contains either the one current campaign or an empty array. This avoids transferring the account's campaign history.

A replay with the identical fields, account and agent returns the campaign's current state without another create event. A changed principal, request body or removed draft returns a conflict for the same request ID. Two accounts can independently create campaigns. Removing an account deletes its request records. The payload hash covers the normalized start and end dates, goal, audience, channels, budget, name, objective and agent. It does not contain a token or an extra copy of the objective.

If a reply is lost, look up the original ID and read the campaign to verify its status. An empty result after uncertain delivery needs reconciliation. A pending approval must be checked with the same organization and the original agent. Never retry with a different request ID, silently raise a budget or use the launch tool to test connectivity.

## Review an imported campaign

Search the Campaigns list by name, objective or Orbit decision ID. The final line of an imported objective contains a decision UUID. Reviewers can copy it from the details view. This textual reference cannot verify a source, authenticate a user or authorize spending. Verify the receipt in the originating workspace.

**Review and start** shows the content budget, prior spend, dates and enabled lanes. Cancel to leave a draft untouched. The content budget excludes separately governed ad platform charges. The reviewed snapshot covers the campaign and its lane records. Spend can change separately while work is in flight.

A detail read returns `launch_revision`. The web app sends this as `expected_revision` in the start request. The server locks the campaign and its lane rows, compares the revision, and returns 409 if the reviewed snapshot has changed. The SDK and `start_campaign` MCP tool accept the same optional parameter. Use the exact revision in any separately approved launch. Obtain a fresh review on conflict. Existing bodyless calls remain supported. Orbit's delivery process never calls this tool.

## Operations and rollback

Monitor conflict counts, missing acknowledgements, campaign status and outbox lag. Use the Admetos request trace to follow an incident. Keep approval data, tokens and objectives out of logs. Pause new deliveries first. Return to the previous API and web version if necessary. Keep the additive table while retries are possible. The rollback SQL removes the receipt history and is suitable only after all delivery producers and pending calls have been reconciled.

Run tests against a disposable PostgreSQL database. The integration fixtures create synthetic accounts. Run `python scripts/migrate.py up` followed by `python -m pytest tests/integration/test_pg_admetos_outbox.py tests/test_mcp_hosted.py tests/test_admetos_members.py`. Run the web type check, both linters, tests and production build from `web/`. The Orbit repository also contains the cross-product browser and gateway fixtures.
