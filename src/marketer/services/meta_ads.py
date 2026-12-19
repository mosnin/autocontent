"""A dedicated Meta account connection. Credentials never cross account boundaries."""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime, timedelta, date
from decimal import Decimal, InvalidOperation

import httpx

from ..config import settings
from ..repos import ads

GRAPH = "https://graph.facebook.com/v27.0/"


class Held(RuntimeError):
    """Public diagnostic with no provider payload."""


def check(condition, message="Invalid Meta response"):
    if not condition:
        raise Held(message)


def digits(value):
    check(re.fullmatch("[0-9]{1,24}", str(value)))
    return str(value)


def money(value):
    try:
        amount = Decimal(str(value))
        check(
            amount.is_finite()
            and 0 <= amount < 10**10
            and amount == amount.quantize(Decimal("0.01"))
        )
        return amount
    except InvalidOperation:
        raise Held("Invalid USD value") from None


def binding(account):
    return f"{account.user_id}:{account.id}:{account.external_account_id}"


class Meta:
    def __init__(self, account):
        secret = settings.meta_bindings.get(binding(account))
        check(
            settings.ads_enabled
            and account.platform == "meta_ads"
            and account.currency == "USD"
            and secret
            and secret.get_secret_value(),
            "Meta connection unavailable",
        )
        self.account = digits(account.external_account_id.removeprefix("act_"))
        self.client = httpx.AsyncClient(
            base_url=GRAPH,
            headers={"Authorization": "Bearer " + secret.get_secret_value()},
            timeout=10,
            follow_redirects=False,
        )

    async def read(self, path, **params):
        try:
            response = await self.client.get(path, params=params)
            check(response.is_success, "Meta read failed")
            data = response.json()
            check(isinstance(data, dict) and "error" not in data)
            return data
        except (httpx.HTTPError, ValueError):
            raise Held("Meta read unavailable") from None

    async def verify(self):
        data = await self.read("act_" + self.account, fields="account_id,currency,timezone_name")
        check(
            data.get("account_id") == self.account
            and data.get("currency") == "USD"
            and data.get("timezone_name") in {"UTC", "Etc/UTC", "Etc/GMT", "GMT"},
            "Expected a matching USD account on UTC",
        )

    async def campaign(self, remote):
        row = await self.read(digits(remote), fields="id,account_id,status,daily_budget")
        check(
            row.get("account_id") == self.account and row.get("id") == remote,
            "Campaign ownership mismatch",
        )
        check(row.get("status") in ("ACTIVE", "PAUSED"), "Unsupported campaign state")
        cents = int(digits(row.get("daily_budget")))
        check(cents > 0, "Campaign level daily budget required")
        return row["status"].lower(), money(Decimal(cents) / 100)

    async def daily(self, remote=None):
        today = datetime.now(UTC).date()
        start = today - timedelta(days=39)
        path = (digits(remote) if remote else "act_" + self.account) + "/insights"
        fields = "account_id,account_currency,spend,impressions,clicks" + (
            ",campaign_id" if remote else ""
        )
        response = await self.read(
            path,
            fields=fields,
            time_increment="1",
            limit="100",
            time_range=json.dumps({"since": str(start), "until": str(today)}),
        )
        # At daily granularity this range must fit one page. Reject partial results.
        paging = response.get("paging", {})
        check(isinstance(paging, dict) and not paging.get("next"), "Partial Meta history")
        check(isinstance(response.get("data"), list) and len(response["data"]) <= 40)
        result = {}
        for row in response["data"]:
            check(
                isinstance(row, dict)
                and row.get("account_id") == self.account
                and row.get("account_currency") == "USD"
            )
            check(not remote or row.get("campaign_id") == remote)
            try:
                day = date.fromisoformat(str(row.get("date_start")))
            except ValueError:
                raise Held("Invalid date") from None
            check(start <= day <= today and day not in result and row.get("date_stop") == str(day))
            result[day] = dict(
                date=day,
                spend_usd=money(row.get("spend")),
                clicks=int(digits(row.get("clicks"))),
                impressions=int(digits(row.get("impressions"))),
            )
        return list(result.values())

    async def guard_growth(self, account, remote, budget):
        check(
            settings.meta_growth_enabled and account.daily_cap_usd and account.monthly_cap_usd,
            "Growth requires explicit enablement and both caps",
        )
        campaigns = await self.read("act_" + self.account + "/campaigns", fields="id", limit="2")
        check(
            campaigns.get("data") == [{"id": remote}]
            and isinstance(campaigns.get("paging", {}), dict)
            and not campaigns.get("paging", {}).get("next"),
            "Growth requires a dedicated single campaign account",
        )
        history = await self.daily()
        today = datetime.now(UTC).date()
        check(history, "No account spend history to verify")
        spent = sum(x["spend_usd"] for x in history if x["date"] == today)
        month = sum(x["spend_usd"] for x in history if x["date"] >= today.replace(day=1))
        check(
            spent + budget <= account.daily_cap_usd and month + budget <= account.monthly_cap_usd,
            "Insufficient spend headroom",
        )

    async def write_once(self, remote, change):
        try:
            response = await self.client.post(digits(remote), data=change)
            if not response.is_success:
                logging.getLogger(__name__).warning(
                    "Meta returned HTTP %s. Verifying the requested state.", response.status_code
                )
        except httpx.HTTPError:
            # A lost response can be a committed update. Only readback decides.
            logging.getLogger(__name__).warning("Meta dispatch response lost. Checking receipt.")


async def metrics(account):
    campaigns = await ads.list_campaigns(account.user_id, ad_account_id=account.id, limit=101)
    check(len(campaigns) <= 100, "Split account sync above 100 campaigns")
    rows = []
    seen = set()
    api = Meta(account)
    async with api.client:
        await api.verify()
        for campaign in campaigns:
            remote = campaign.external_campaign_id
            if remote:
                check(remote not in seen, "Duplicate campaign mapping")
                seen.add(remote)
                await api.campaign(remote)
                rows.extend(
                    dict(row, campaign_id=campaign.id, remote=remote)
                    for row in await api.daily(remote)
                )
    return rows


async def bind_campaign(account, campaign_id, remote):
    """Import an existing campaign into an unused draft, with no provider write."""
    from ..db import get_pool

    api = Meta(account)
    async with api.client:
        await api.verify()
        status, budget = await api.campaign(remote)
    pool = await get_pool()
    async with pool.acquire() as conn, conn.transaction():
        owner = await conn.fetchval(
            """select id from ad_accounts where id=$1 and user_id=$2
          and external_account_id=$3 and status='active' for update""",
            account.id,
            account.user_id,
            account.external_account_id,
        )
        check(owner, "Expected an active account")
        check(
            not await conn.fetchval(
                "select 1 from ad_campaigns where ad_account_id=$1 and external_campaign_id=$2",
                account.id,
                remote,
            ),
            "Campaign already linked",
        )
        saved = await conn.fetchval(
            """update ad_campaigns set external_campaign_id=$1,
          status=$2,daily_budget_usd=$3,updated_at=now() where user_id=$4 and ad_account_id=$5
          and id=$6 and external_campaign_id='' and status='draft' and lifetime_budget_usd is null
          and not exists(select 1 from ad_metrics_daily where campaign_id=$6)
          and not exists(select 1 from ad_approvals where campaign_id=$6)
          returning id""",
            remote,
            status,
            budget,
            account.user_id,
            account.id,
            campaign_id,
        )
        check(saved, "Expected an unused local draft")
        await conn.execute(
            """insert into ad_actions_log(user_id,actor,action,platform,target_type,target_id,after_json)
          values ($1,'system','campaign.link','meta_ads','ad_campaign',$2,$3)""",
            account.user_id,
            str(saved),
            json.dumps({"remote": remote, "status": status, "daily_budget_usd": str(budget)}),
        )
