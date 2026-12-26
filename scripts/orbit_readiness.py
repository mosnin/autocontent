"""Read-only preflight for the Orbit → Admetos → Marketer draft receiver.

Only local settings and PostgreSQL catalog queries are used. No HTTP, no writes,
no Yoyo backend (its initialization can create tables), no customer row reads.
"""

from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
import json
from urllib.parse import urlsplit

import psycopg2

from scripts.migrate import bundled_migrations

_RECEIPT = "0056_campaign_requests"
_EXPECTED_COLUMNS = {
    "user_id": ("text", True),
    "request_id": ("uuid", True),
    "request_hash": ("text", True),
    "campaign_id": ("uuid", False),
    "created_at": ("timestamp with time zone", True),
}
_EXPECTED_CONSTRAINTS = {
    ("p", ("user_id", "request_id"), "", (), " "),
    ("u", ("campaign_id",), "", (), " "),
    ("f", ("user_id",), "users", ("id",), "c"),
    ("f", ("campaign_id",), "campaigns", ("id",), "n"),
}


@dataclass(frozen=True)
class Snapshot:
    # For internal comparison only. Never return catalog names, DSNs or settings.
    target: tuple
    history: tuple
    receipt: bool | None
    permissions: bool


def _receipt_shape(cur) -> bool:
    cur.execute(
        """select attname, format_type(atttypid, atttypmod), attnotnull
        from pg_catalog.pg_attribute where attrelid = 'campaign_requests'::regclass
        and attnum > 0 and not attisdropped"""
    )
    columns = {name: (kind, required) for name, kind, required in cur.fetchall()}
    cur.execute(
        """select c.contype,
        array(select attname from unnest(c.conkey) with ordinality k(id,n)
              join pg_catalog.pg_attribute a on a.attnum=k.id and a.attrelid=c.conrelid
              order by n),
        coalesce((case when c.confrelid > 0 then c.confrelid::regclass::text end),''),
        array(select attname from unnest(c.confkey) with ordinality k(id,n)
              join pg_catalog.pg_attribute a on a.attnum=k.id and a.attrelid=c.confrelid
              order by n),
        c.confdeltype
        from pg_catalog.pg_constraint c where c.conrelid = 'campaign_requests'::regclass
        and c.convalidated and not c.condeferrable"""
    )
    constraints = {
        (k, tuple(keys), table, tuple(target), action)
        for k, keys, table, target, action in cur.fetchall()
    }
    return all(
        columns.get(name) == shape for name, shape in _EXPECTED_COLUMNS.items()
    ) and _EXPECTED_CONSTRAINTS.issubset(constraints)


def inspect_database(url: str) -> Snapshot:
    url = url.replace("postgresql+asyncpg://", "postgresql://").replace(
        "postgres+asyncpg://", "postgres://"
    )
    with closing(psycopg2.connect(url, connect_timeout=5)) as conn:
        conn.set_session(readonly=True, isolation_level="REPEATABLE READ")
        with conn.cursor() as cur:
            cur.execute("set local statement_timeout='5s'")
            cur.execute("select current_setting('transaction_read_only')")
            if cur.fetchone() != ("on",):
                raise RuntimeError("Expected a read-only transaction")
            cur.execute(
                """select current_database(), current_schema(), oid,
                to_regclass('_yoyo_migration')::oid, to_regclass('campaign_requests')::oid
                from pg_catalog.pg_database where datname=current_database()"""
            )
            target = cur.fetchone()
            history = ()
            if target[3] is not None:
                cur.execute(
                    "select migration_id, migration_hash from _yoyo_migration "
                    "order by migration_id, migration_hash"
                )
                history = tuple(cur.fetchall())
            receipt = None if target[4] is None else _receipt_shape(cur)
            permissions = False
            if receipt:
                cur.execute(
                    """select bool_and(has_table_privilege(t, p))
                    from unnest(array['campaigns','campaign_requests']) t
                    cross join unnest(array['INSERT','UPDATE','SELECT']) p"""
                )
                permissions = bool(cur.fetchone()[0])
        conn.rollback()
    return Snapshot(target, history, receipt, permissions)


def compare(snapshot: Snapshot, runtime: Snapshot, migrations) -> dict:
    expected = {m.id: m.hash for m in migrations}
    applied = dict(snapshot.history)
    unknown = applied.keys() - expected.keys()
    mismatched = [k for k in applied.keys() & expected.keys() if applied[k] != expected[k]]
    pending = sorted(expected.keys() - applied.keys())
    agree = (
        snapshot.target == runtime.target
        and snapshot.history == runtime.history
        and snapshot.receipt == runtime.receipt
    )
    history_ok = not unknown and not mismatched and len(applied) == len(snapshot.history)
    receipt_ok = snapshot.receipt is (True if _RECEIPT in applied else None)
    compatible = bool(agree and history_ok and receipt_ok)
    return {
        "bundle": len(expected),
        "applied": len(applied),
        "pending": pending,
        "unknown": len(unknown),
        "mismatched": len(mismatched),
        "catalogs_match": agree,
        "compatible": compatible,
        "receipt_schema": snapshot.receipt is True,
        "runtime_table_grants": runtime.permissions,
        "ready": compatible and not pending and runtime.permissions,
    }


def database_plan(direct: str, runtime: str) -> dict:
    migrations = bundled_migrations()
    if not runtime or not direct:
        raise RuntimeError("Database settings required")
    first = inspect_database(direct)
    second = first if direct == runtime else inspect_database(runtime)
    return compare(first, second, migrations)


def check() -> dict:
    from marketer import admetos
    from marketer.config import settings

    identity = False
    try:
        admetos.verify_deployment_identity()
        identity = settings.admetos_required and admetos.enabled()
    except (RuntimeError, ValueError):
        pass
    site = (settings.web_origin or settings.app_url).strip()
    try:
        url = urlsplit(site)
        site_ok = bool(
            url.scheme == "https"
            and url.hostname
            and url.username is None
            and url.password is None
            and url.path in ("", "/")
            and not url.query
            and not url.fragment
        )
    except ValueError:
        site_ok = False
    # A draft-only rollout can keep all usage disabled. Never enable spending here.
    spending_guarded = settings.billing_enabled or not settings.allow_unbilled_usage
    try:
        plan = database_plan(
            settings.database_direct_url or settings.database_url, settings.database_url
        )
    except Exception:
        # Drivers may put connection strings or server details in their exceptions.
        plan = {"ready": False, "error": "database_or_bundle_unavailable"}
    return {
        "managed_sign_in_configured": identity,
        "https_web_origin": site_ok,
        "spending_guarded": spending_guarded,
        "database": plan,
        "local_checks_passed": bool(identity and site_ok and spending_guarded and plan["ready"]),
    }


def main() -> int:
    result = check()
    print(json.dumps(result, indent=2))
    return 0 if result["local_checks_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
