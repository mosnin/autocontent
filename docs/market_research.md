# Company research for a campaign

Open the Brief or a paid campaign and expand Research a competitor with Treg. Open saved retrieves the latest observation for that domain and view without buying data. A new lookup requires an explicit action and a personal Treg token. The token is used for the request only. Never put it in a URL, analytics, logs, or a campaign prompt. Redact X-Treg-Token in any infrastructure that captures request headers. The browser proxy requires an authenticated session and an HTTPS backend.

The only allowed provider operation is POST https://treg.to/call/treg.companies.enrich with a domain. No buyer, campaign or organization data is sent. The provider receives a stable opaque retry key and a price ceiling of at most $0.01. Keep the same tab, domain and token when retrying a failed lookup. After a reload check saved observations and the provider receipt before ordering again. No fallback to the Admetos organization wallet occurs.

Only domain matched company name, industry, country and size are retained with a call receipt, source and time. A missing price remains unknown. A provider may report a different company size after changing its data source. Profile changes do not establish company growth. Observations become stale after 30 days. The campaign view recomputes qualified demand and objections from current evidence on every request, including saved views. A repeated objection requires at least two distinct buyers. An open claim blocks the suggested copy test. No action publishes or changes spend.

The ad campaign must belong to an account connected to Admetos. The Brief also supports independent domain lookups. Use tests/test_market_research.py and tests/integration/test_pg_market.py to replay acceptance checks without a paid account.

Provider references https://treg.to/integrate.md and https://treg.to/catalog/companies
