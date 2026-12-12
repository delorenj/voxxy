"""PgClientStore (migrations/005_clients.sql) against a real postgres: the same rules as MemoryClientStore.

Skipped unless VOX_TEST_DATABASE_URL points at a THROWAWAY database (see test_consent_store_pg.py for how to start one;
never point it at the live `vox` database).
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import asyncpg
import pytest

from app import clients as clients_mod

DSN = os.environ.get("VOX_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not DSN, reason="VOX_TEST_DATABASE_URL not set (needs a throwaway postgres)")
ROOT = Path(__file__).resolve().parents[1]


def run(scenario):
    async def inner():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
        try:
            await pool.execute((ROOT / "init.sql").read_text())
            for sql in sorted((ROOT / "migrations").glob("*.sql")):
                await pool.execute(sql.read_text())
                await pool.execute(sql.read_text())  # migrations are idempotent
            await pool.execute("TRUNCATE vox_client_invites, vox_clients")
            for store in (clients_mod.PgClientStore(pool), clients_mod.MemoryClientStore()):
                await scenario(store)
                await pool.execute("TRUNCATE vox_client_invites, vox_clients")
        finally:
            await pool.close()

    asyncio.run(inner())


def test_invite_join_once_rejoin_and_revoke() -> None:
    async def scenario(store):
        now = 1_800_000_000.0
        c = await store.invite("pete", ["house-f1"], 20_000, "code1", now + 60)
        assert (c.name, c.voices, c.daily_chars, c.key_sha256) == ("pete", ["house-f1"], 20_000, None)
        assert await store.redeem("code1", "key1", now + 61) is None, "an expired code"
        await store.invite("pete", ["house-f1", "house-m1"], 30_000, "code2", now + 600)
        assert await store.redeem("code1", "key1", now) is None, "a re-invite voids the unused link"
        joined = await store.redeem("code2", "key2", now)
        assert joined.voices == ["house-f1", "house-m1"] and joined.key_sha256 == "key2" and joined.joined_at
        assert await store.redeem("code2", "key3", now) is None, "used once"
        assert (await store.by_key("key2")).name == "pete"
        await store.invite("pete", ["house-f1"], 30_000, "code3", now + 600)
        assert (await store.by_key("key2")).voices == ["house-f1"], "a re-invite narrows a joined key at once"
        assert (await store.redeem("code3", "key4", now)).key_sha256 == "key4"
        assert await store.by_key("key2") is None, "joining again replaces the key"
        assert await store.revoke("pete", now) is True
        assert await store.by_key("key4") is None
        assert await store.revoke("nobody", now) is False
        assert [x.name for x in await store.list()] == ["pete"]

    run(scenario)
