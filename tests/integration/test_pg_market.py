import os
from uuid import uuid4

import pytest
from marketer import db
from marketer.research import market
from marketer.revenue.sources import SourceRefused


@pytest.mark.skipif(not os.getenv("MARKETER_DATABASE_URL"), reason="Requires PostgreSQL")
async def test_scoped_history_and_receipt_reuse(monkeypatch):
    db._pool = None
    pool = await db.get_pool()
    users = [str(uuid4()) for _ in range(2)]
    calls = []

    async def provider(user, request, token):
        calls.append(user)
        return str(len(calls)), 25, {"size": str(len(calls))}

    monkeypatch.setattr(market, "fetch_company", provider)
    try:
        for user in users:
            await pool.execute(
                "insert into users (id,email) values ($1,$2)", user, user + "@example.test"
            )
        req = market.Lookup(request_id=uuid4(), domain="example.com", max_cost_micros=10000)
        with pytest.raises(SourceRefused):
            await market.lookup(users[0], req.model_copy(update={"campaign_id": uuid4()}), "test")
        assert not calls
        one = await market.lookup(users[0], req, "test")
        assert await market.lookup(users[0], req, "test") == one
        saved = req.model_copy(update={"request_id": uuid4(), "saved_only": True})
        assert await market.lookup(users[0], saved, "") == one
        with pytest.raises(SourceRefused):
            await market.lookup(users[1], saved, "")
        assert calls == [users[0]]
        with pytest.raises(SourceRefused):
            await market.lookup(users[0], req.model_copy(update={"domain": "other.org"}), "test")
        assert (await market.lookup(users[1], req, "test"))["changes"] == {}
        newest = await market.lookup(
            users[0], req.model_copy(update={"request_id": uuid4()}), "test"
        )
        assert newest["changes"] == {"size": {"previous": "1", "current": "3"}}
        assert calls == [users[0], users[1], users[0]]
    finally:
        await pool.execute("delete from users where id=any($1::text[])", users)
        await db.close_pool()
