-- 005_clients.sql
--
-- Client keys (app/clients.py): a scoped key for one outside listener (a Genesis client's Mac, a customer's script).
--   vox_clients          one row per client: the voices its key may speak in, its daily character budget, the
--                        sha256 of its current key (NULL until it joins, and after a revoke), when it joined or was
--                        revoked. The key itself is never stored: it is minted at join and returned once.
--   vox_client_invites   one row per single-use join link: the sha256 of its code, the client, when it expires and
--                        when it was spent. A new invite deletes the client's unused ones.
--
-- Apply against the host postgres `vox` database (the app does NOT apply migrations itself):
--   mise run migrate        # applies every migrations/*.sql; all of them are idempotent
--
-- Rollback:
--   DROP TABLE IF EXISTS vox_client_invites; DROP TABLE IF EXISTS vox_clients;

CREATE TABLE IF NOT EXISTS vox_clients (
    name        text PRIMARY KEY CHECK (name ~ '^[a-z0-9][a-z0-9-]{0,39}$'),
    voices      text[]      NOT NULL,
    daily_chars integer     NOT NULL CHECK (daily_chars BETWEEN 1000 AND 1000000),
    key_sha256  text UNIQUE,
    created_at  timestamptz NOT NULL DEFAULT now(),
    joined_at   timestamptz,
    revoked_at  timestamptz
);

CREATE TABLE IF NOT EXISTS vox_client_invites (
    code_sha256 text PRIMARY KEY,
    name        text        NOT NULL REFERENCES vox_clients (name) ON DELETE CASCADE,
    created_at  timestamptz NOT NULL DEFAULT now(),
    expires_at  timestamptz NOT NULL,
    used_at     timestamptz
);
CREATE INDEX IF NOT EXISTS vox_client_invites_name_idx ON vox_client_invites (name) WHERE used_at IS NULL;
