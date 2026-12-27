#!/bin/bash
# shellcheck shell=bash
#
# Shared helpers for working with ASM3 multi-database installations.

is_truthy() {
    case "$(echo "$1" | tr '[:upper:]' '[:lower:]')" in
        1|true|yes|on) return 0 ;;
        *) return 1 ;;
    esac
}

# load_database_entries [backup]
#   With "backup", an alias also listed in ASM3_BACKUP_DATABASES_MAP uses the details given
#   there. The hosted database needs this: the app's own login can't read every schema, so
#   its dump would fail. Returns 1 if that map can't be used, so that a mistake in it stops
#   the backup instead of quietly dumping something else.
load_database_entries() {
    DATABASE_ENTRIES=()
    local backup_map=""
    if [ "${1:-}" = "backup" ]; then
        backup_map="${ASM3_BACKUP_DATABASES_MAP:-}"
    fi

    local multi_flag="${ASM3_MULTIPLE_DATABASES:-}"
    local multi_type="${ASM3_MULTIPLE_DATABASES_TYPE:-map}"
    local map_json="${ASM3_MULTIPLE_DATABASES_MAP:-}"

    if is_truthy "$multi_flag" && [ "$multi_type" = "map" ] && [ -n "$map_json" ]; then
        local python_output
        if python_output="$(
            BACKUP_MAP="$backup_map" python3 -c "import json, os, sys
raw = os.environ.get('ASM3_MULTIPLE_DATABASES_MAP', '').strip()
if not raw:
    sys.exit(0)
try:
    parsed = json.loads(raw)
    backup = json.loads(os.environ.get('BACKUP_MAP', '').strip() or '{}')
    unknown = sorted(set(backup) - set(parsed))
    if unknown:
        raise ValueError('ASM3_BACKUP_DATABASES_MAP has unknown aliases: ' + ', '.join(unknown))
    parsed.update(backup)
except Exception as exc:
    sys.exit('ERROR:' + str(exc))
for alias, info in parsed.items():
    print('{alias}|{dbtype}|{host}|{port}|{username}|{password}|{database}'.format(
        alias=alias,
        dbtype=info.get('dbtype', ''),
        host=info.get('host', ''),
        port=info.get('port', ''),
        username=info.get('username', ''),
        password=info.get('password', ''),
        database=info.get('database', '')
    ))
"
        )"; then
            if [[ $python_output == ERROR:* ]]; then
                printf 'WARNING: %s\n' "$python_output" >&2
            elif [ -n "$python_output" ]; then
                if [ "${BASH_VERSINFO[0]:-0}" -ge 4 ] 2>/dev/null; then
                    mapfile -t DATABASE_ENTRIES <<<"$python_output"
                else
                    DATABASE_ENTRIES=()
                    while IFS= read -r line; do
                        DATABASE_ENTRIES+=("$line")
                    done <<<"$python_output"
                fi
            fi
        else
            printf 'WARNING: Unable to parse ASM3_MULTIPLE_DATABASES_MAP\n' >&2
            if [ -n "$backup_map" ]; then
                return 1
            fi
        fi
    fi

    if [ ${#DATABASE_ENTRIES[@]} -eq 0 ]; then
        # Fall back to the single-database values from the base configuration.
        local fallback_alias="${ASM3_DBNAME:-default}"
        DATABASE_ENTRIES=("${fallback_alias}|${ASM3_DBTYPE:-POSTGRESQL}|${ASM3_DBHOST:-postgres}|${ASM3_DBPORT:-5432}|${ASM3_DBUSERNAME:-asm3}|${ASM3_DBPASSWORD:-asm3}|${ASM3_DBNAME:-asm3}")
    fi
}

describe_database_entries() {
    local entry
    for entry in "${DATABASE_ENTRIES[@]}"; do
        IFS="|" read -r alias dbtype host port username _password database <<<"$entry"
        printf "%s -> %s (%s@%s:%s)\n" "$alias" "$database" "$username" "$host" "$port"
    done
}

is_local_database() {
    case "${1:-}" in
        ""|postgres|localhost|127.0.0.1) return 0 ;;
        *) return 1 ;;
    esac
}

# pg_tool <command> [args...]
#   Runs a Postgres client tool for the current entry ($host, $port, $username, $password,
#   $database). The local database uses the tools in the postgres container, as before. A
#   hosted one runs a newer Postgres, and pg_dump refuses servers newer than itself, so that
#   uses a throwaway container on the same network, from ASM3_PG_CLIENT_IMAGE.
pg_tool() {
    if is_local_database "${host:-}"; then
        docker exec -i "$POSTGRES_CONTAINER_ID" env \
            PGPASSWORD="$password" PGUSER="$username" PGDATABASE="$database" \
            PGHOST=localhost PGPORT="${port:-5432}" \
            "$@"
        return
    fi
    # Compose services (pgbouncer) are single names and don't use TLS. Anything else is
    # reached over the internet, so require TLS and check the server's certificate.
    local sslmode="disable" sslrootcert=""
    case "$host" in
        *.*) sslmode="verify-full"; sslrootcert="system" ;;
    esac
    PGPASSWORD="$password" docker run --rm -i \
        --network "container:$POSTGRES_CONTAINER_ID" \
        -e PGPASSWORD -e PGUSER="$username" -e PGDATABASE="$database" \
        -e PGHOST="$host" -e PGPORT="${port:-5432}" -e PGCONNECT_TIMEOUT=15 \
        -e PGSSLMODE="$sslmode" -e PGSSLROOTCERT="$sslrootcert" \
        "${ASM3_PG_CLIENT_IMAGE:-postgres:18-alpine}" "$@"
}
