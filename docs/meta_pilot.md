# Meta pilot

Use a dedicated USD account on UTC with a campaign level daily budget. Apply migration 0056 first. Leave live writes and growth disabled for initial verification. This adapter does not create remote ads or change end dates.

1. Use an active Meta account record whose external ID is the verified account number with an optional act_ prefix. Store a dedicated access token in the secret manager as a value of MARKETER_META_BINDINGS, a JSON mapping from USER:LOCAL_ACCOUNT_UUID:EXACT_EXTERNAL_ACCOUNT_ID to token. Set MARKETER_ADS_ENABLED for the pilot. Never commit the mapping.
2. Create a fresh local ad campaign draft. Run python scripts/meta_campaign.py link --user USER --account UUID --draft DRAFT_UUID --remote CAMPAIGN_NUMBER to import the remote configuration. This makes read requests only.
3. Run the same command with sync in place of link and omit the draft and remote flags. The hourly Inngest job also syncs configured users when mounted. The latest 40 UTC dates are eligible for delivery corrections. A missing date is unknown. Revenue and conversions have independent sources. The automatic budget optimizer skips linked campaigns.
4. Only after operator review, MARKETER_META_WRITES_ENABLED enables approved reductions and pauses. Growth and activation additionally require MARKETER_META_GROWTH_ENABLED, both caps, one campaign on the account and available spend history. Provider reporting can lag. Maintain a provider spending limit and keep other writers off this account. The checks are admission controls, not guarantees of future spend.
5. Each linked operation requires a human decision. An unconfirmed dispatch blocks subsequent mutations on that account. Run recover using the same user and account to check the provider without dispatching again. Automatic sync also checks pending dispatches. If the provider never applies the change, keep it held and investigate the provider history before retiring the operation. For an urgent stop use Meta directly. The local kill switch blocks growth and does not stop existing delivery.

Provider contract reference https://developers.facebook.com/docs/marketing-api/insights/
