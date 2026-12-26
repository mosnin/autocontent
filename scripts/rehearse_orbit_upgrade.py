"""Rehearse a 17-migration upgrade, including restore, on disposable local Postgres.

Run with `python -m scripts.rehearse_orbit_upgrade` after pulling postgres:17-alpine.
This script never accepts a DSN, mounts a volume or reads application settings.
Optionally pass --legacy-dir from the archived source revision to verify SQL parity.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import subprocess
import tempfile
import time
from contextlib import closing, contextmanager
from pathlib import Path

import psycopg2
from psycopg2 import sql
from yoyo import get_backend, read_migrations

from scripts import migrate
from scripts.orbit_readiness import database_plan

IMAGE = "postgres:17-alpine"
TABLES = (
    "users",
    "niches",
    "jobs",
    "articles",
    "spend_ledger",
    "credit_transactions",
    "ad_accounts",
    "admin_audit_log",
    "ad_campaigns",
)

SEED = """
insert into users (id,email,global_daily_cap_usd,credit_balance_usd,role,
                   suspended_at,suspended_reason,email_notifications)
select 'fixture-' || i, i || '@example.invalid', i%%84+5, i * 0.0143,
       (case when i%%200=0 then 'admin' else 'user' end)::user_role,
       case when i%%31=0 then now() end, case when i%%31=0 then 'Fixture' end,
       i%%3=0 from generate_series(1,%s) i;

insert into niches(user_id,title,description,target_audience,hashtags,visual_style,voice,
                   target_duration_sec, scene_count, posting_windows, platforms,
                   daily_spend_cap_usd, approve_before_post, character_description)
select id, 'Research ' || id, 'Draft', 'Reviewers', array['example'],'minimal', 'neutral',
       30, 5, '[]', array['youtube'], 4, true, 'Editorial'
from users;

insert into jobs(user_id, niche_id, status, platform, payload)
select user_id,id,s::job_status, 'youtube',jsonb_build_object('revision',1,'fixture',s)
from niches cross join unnest(array['queued','done','failed']) s;

insert into articles(user_id,niche_id,status,topic,title,article_markdown)
select user_id,id,'done','Data','Research ' || user_id,'# Draft' || chr(10) || 'α → β'
from niches;

insert into spend_ledger(user_id,niche_id,job_id,provider,sku,units,cost_usd)
select user_id,niche_id,id,'fixture','noop',1,0.0017 from jobs where status='done';

insert into credit_transactions(user_id,amount_usd,kind,reference)
select id,credit_balance_usd,'topup','fixture-' || id from users;

insert into ad_accounts(user_id,platform,external_account_id,killswitch,daily_cap_usd,monthly_cap_usd)
select id,'google','fixture-' || id,true,10,100 from users;

insert into ad_campaigns(user_id,ad_account_id,name,objective,status)
select user_id,id,'Archived test','awareness','draft' from ad_accounts;

insert into admin_audit_log(actor_id,action,metadata)
select id,'fixture.recorded','{"verified":true}' from users where role='admin';
"""


def run(*args: str, **kwargs) -> bytes:
    return subprocess.run(["docker", *args], stdout=subprocess.PIPE, check=True, **kwargs).stdout


@contextmanager
def postgres():
    # Refuse remote Docker contexts to keep both the database and the test local.
    if os.environ.get("DOCKER_HOST") or not run(
        "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"
    ).strip().startswith(b"unix://"):
        raise RuntimeError("Use a local Docker context.")
    password = secrets.token_hex(32)
    container = (
        run(
            "run",
            "--pull=never",
            "--rm",
            "--detach",
            "-e",
            "POSTGRES_PASSWORD",
            "-p",
            "127.0.0.1::5432",
            IMAGE,
            env=dict(os.environ, POSTGRES_PASSWORD=password),
        )
        .decode()
        .strip()
    )
    try:
        port = int(run("port", container, "5432/tcp").decode().split(":")[-1])
        root = f"postgresql://postgres:{password}@127.0.0.1:{port}/"
        for _ in range(150):
            try:
                with closing(psycopg2.connect(root + "postgres", connect_timeout=2)) as conn:
                    conn.autocommit = True
                    with conn.cursor() as cur:
                        cur.execute("create database rehearsal")
                        cur.execute("create database restored")
                break
            except psycopg2.OperationalError:
                time.sleep(0.1)
        else:
            raise RuntimeError("Disposable Postgres did not start.")
        yield container, root
    finally:
        run("rm", "--force", container)


def legacy_files(archive: Path | None, dest: Path) -> None:
    migrations = [m.id for m in migrate.bundled_migrations() if int(m.id[:4]) <= 17]
    if len(migrations) != 17:
        raise RuntimeError("Expected 17 legacy migrations.")
    for name in migrations:
        for suffix in (".sql", ".rollback.sql"):
            path = migrate.MIGRATIONS_DIR / (name + suffix)
            if archive and (archive / path.name).read_bytes() != path.read_bytes():
                raise RuntimeError("Legacy migration mismatch: " + name)
            shutil.copyfile(path, dest / path.name)


def snapshot(url: str, fields=None):
    snapshot_fields, values = {}, {}
    with closing(psycopg2.connect(url)) as conn, conn.cursor() as cur:
        for table in TABLES:
            cur.execute(
                sql.SQL("select {} from {} order by id").format(
                    sql.SQL("*")
                    if fields is None
                    else sql.SQL(",").join(map(sql.Identifier, fields[table])),
                    sql.Identifier(table),
                )
            )
            snapshot_fields[table] = [c.name for c in cur.description]
            values[table] = cur.fetchall()
    return snapshot_fields, values


def rehearse(tenants: int, archive: Path | None):
    if not 1 <= tenants <= 10000:
        raise ValueError("Use 1 to 10,000 synthetic accounts.")
    migrate._install_empty_sql_skip()
    with tempfile.TemporaryDirectory() as folder, postgres() as (container, root):
        legacy_files(archive, Path(folder))
        old = read_migrations(folder)
        url = root + "rehearsal"
        plan = database_plan(url, url)
        if plan["applied"] or not plan["compatible"] or plan["ready"]:
            raise RuntimeError("Unexpected blank preflight")
        with closing(psycopg2.connect(url)) as conn, conn.cursor() as cur:
            cur.execute("select to_regclass('_yoyo_migration')")
            if cur.fetchone() != (None,):
                raise RuntimeError("Preflight changed a blank database.")
        backend = get_backend(url)
        with backend.lock():
            backend.apply_migrations(backend.to_apply(old))
        with closing(psycopg2.connect(url)) as conn, conn.cursor() as cur:
            cur.execute(SEED, (tenants,))
            conn.commit()
        fields, records = snapshot(url)
        backup = run(
            "exec", container, "pg_dump", "-U", "postgres", "-Fc", "--no-owner", "rehearsal"
        )
        run(
            "exec",
            "-i",
            container,
            "pg_restore",
            "-U",
            "postgres",
            "--no-owner",
            "--exit-on-error",
            "-d",
            "restored",
            input=backup,
        )
        total = len(migrate.bundled_migrations())
        if database_plan(url, root + "restored")["compatible"]:
            raise RuntimeError("Mismatched runtime and migrator accepted.")
        results = {}
        for database in ("rehearsal", "restored"):
            dsn = root + database
            if migrate.status(dsn) != {"applied": 17, "pending": total - 17}:
                raise RuntimeError("Unexpected baseline")
            plan = database_plan(dsn, dsn)
            if plan["applied"] != 17 or not plan["compatible"] or plan["ready"]:
                raise RuntimeError("Expected compatible baseline.")
            for step in ("initial", "upgrade", "retry"):
                if step != "initial":
                    migrate.up(dsn)
                    plan = database_plan(dsn, dsn)
                    if not plan["ready"]:
                        raise RuntimeError(f"Preflight failed on upgraded database {plan}")
                    if migrate.status(dsn) != {"applied": total, "pending": 0}:
                        raise RuntimeError("Pending migrations after upgrade")
                    with closing(psycopg2.connect(dsn)) as conn, conn.cursor() as cur:
                        cur.execute(
                            "select (select count(*) from campaigns), "
                            "(select count(*) from campaign_requests)"
                        )
                        if cur.fetchone() != (0, 0):
                            raise RuntimeError("Unexpected campaign creation")
                after = snapshot(dsn, fields)[1]
                for table in TABLES:
                    if after[table] != records[table]:
                        raise RuntimeError(f"Legacy data changed in {table} during {step}.")
            results[database] = {"applied": total, "pending": 0, "replay": "identical"}
        return {
            "tenants": tenants,
            "migration_baseline": 17,
            "archive_matched": bool(archive),
            "rows_checked": {k: len(v) for k, v in records.items()},
            "databases": results,
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--legacy-dir", type=Path)
    parser.add_argument("--tenants", type=int, default=1000)
    args = parser.parse_args()
    print(json.dumps(rehearse(args.tenants, args.legacy_dir), indent=2))
