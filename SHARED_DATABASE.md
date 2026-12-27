# Running on a hosted database shared with the new application

By default ASM3 uses the `postgres` container. These steps point it at a hosted Postgres
database that the new application also uses, through a PgBouncer container.

- **Why PgBouncer:** ASM3 opens a new connection for every query. To a hosted database each
  one costs a full TLS and password handshake. PgBouncer keeps a few connections open instead.
- **Off by default:** without `COMPOSE_PROFILES=shared-db` nothing here runs, and backups and
  maintenance work as before.

## Install the scripts (safe before switching)

Cron runs copies in `/usr/local/bin`, so after a `git pull` that changes them:

```bash
cd /root/asm3-custom
sudo cp custom_scripts/_multi_db.sh custom_scripts/backup-databases-external.sh /usr/local/bin/
sudo cp custom_scripts/run-db-maintenance-external.sh /usr/local/bin/asm3-db-maintenance
sudo cp custom_scripts/monitor-system.sh /usr/local/bin/asm3-monitor-system
```

Don't use `make install-cron` for this on do22: it would also schedule the weight monitor every
minute, which do22 doesn't run.

## Switch on

1. Copy `.env` to a dated backup, then set in `.env`:
   - `COMPOSE_PROFILES=shared-db` and the `SHARED_DB_*` values (see `.env.example`).
   - In `ASM3_MULTIPLE_DATABASES_MAP`, the live alias: host `pgbouncer`, port `6432`, and the
     same username, password and database as `SHARED_DB_*`. The database must be called `asm3`:
     ASM3 uses its name as the folder for uploaded files in S3.
   - `ASM3_BACKUP_DATABASES_MAP`: the same alias with the hosted host, port `5432` and a login
     that can read every schema. The app's own login can't read the new application's
     `asm_cf` schema, so without this the nightly backup fails (and logs an error).
2. Start PgBouncer, fetch the backup tools, then recreate ASM3:

   ```bash
   docker compose up -d --build --wait pgbouncer
   docker pull postgres:18-alpine
   docker compose up -d --no-deps asm3
   docker compose restart nginx      # nginx remembers asm3's old address
   ```
3. Check: sign in, open an animal with a photo, save a weight, then run
   `/usr/local/bin/backup-databases-external.sh` and look for `Backup complete`.

## Switch off

Put the old `.env` back, then run `docker compose up -d --no-deps asm3`,
`docker compose restart nginx` and `docker compose rm -sf pgbouncer`. Anything saved on the hosted
database since the switch is not in the old one.

## Restore a hosted backup

The dump comes from Postgres 18, so use version 18 tools, even to restore into an older server:

```bash
docker run --rm -i -e PGPASSWORD postgres:18-alpine \
  pg_restore --no-owner --no-privileges -h HOST -U USER -d EMPTY_DATABASE < backups/backup_ALIAS__DATE.dump
```

Restoring into Postgres 13 ends with exit code 1 and one error, `unrecognized configuration
parameter "transaction_timeout"`. That one is harmless: version 13 doesn't have the setting,
and all the data is restored. Treat any other error as a real failure.

## If something is wrong

- `docker compose logs pgbouncer` shows failed logins and certificate errors.
- The hosted server (PlanetScale PS-5) allows 25 connections in total, and about 18 are left
  for applications. Everything on that server shares them: this pool (`SHARED_DB_POOL_SIZE`,
  default 6), the new application, its trial copy and the nightly backup. If either app
  reports too many connections, lower one of these. Queries beyond the pool size wait their turn.
- The nightly job skips `VACUUM` for a hosted database, which does its own.
