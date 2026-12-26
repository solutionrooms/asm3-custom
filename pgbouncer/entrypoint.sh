#!/bin/sh
# Writes the PgBouncer configuration from the environment, then runs PgBouncer.
#
# ASM3 opens a new connection for every query. To a hosted database each one costs a full
# TLS and password handshake, so PgBouncer keeps a few encrypted connections open and
# hands them out over the internal Docker network.
set -eu
umask 077

for name in SHARED_DB_HOST SHARED_DB_NAME SHARED_DB_USER SHARED_DB_PASSWORD; do
    eval "value=\${$name:-}"
    if [ -z "$value" ]; then
        echo "pgbouncer: $name is not set" >&2
        exit 1
    fi
done

conf=/tmp/pgbouncer
mkdir -p "$conf"

# The auth file quotes values with ", doubled when it appears inside one
quote() { printf '"%s"' "$(printf '%s' "$1" | sed 's/"/""/g')"; }
printf '%s %s\n' "$(quote "$SHARED_DB_USER")" "$(quote "$SHARED_DB_PASSWORD")" > "$conf/userlist.txt"

cat > "$conf/pgbouncer.ini" <<INI
[databases]
$SHARED_DB_NAME = host=$SHARED_DB_HOST port=${SHARED_DB_PORT:-5432} dbname=$SHARED_DB_NAME

[pgbouncer]
listen_addr = 0.0.0.0
listen_port = 6432
unix_socket_dir =
; The app signs in with the same login that PgBouncer uses on the hosted database.
; md5 only crosses the internal Docker network; the port is never published.
auth_type = md5
auth_file = $conf/userlist.txt
; ASM3 relies on ordinary transactions and session settings such as statement_timeout
pool_mode = session
server_reset_query = DISCARD ALL
default_pool_size = ${SHARED_DB_POOL_SIZE:-6}
max_client_conn = 200
; The hosted database's load balancer silently drops connections idle for about 350 s,
; so send keepalives, close idle connections well before that, and check before reuse.
server_idle_timeout = 120
server_lifetime = 900
server_check_delay = 10
server_check_query = select 1
tcp_keepalive = 1
tcp_keepidle = 30
tcp_keepintvl = 10
tcp_keepcnt = 3
server_tls_sslmode = ${SHARED_DB_SSLMODE:-verify-full}
server_tls_ca_file = /etc/ssl/certs/ca-certificates.crt
ignore_startup_parameters = extra_float_digits
; ASM3 connects per query, so per-connection log lines would swamp the log
log_connections = 0
log_disconnections = 0
INI

exec pgbouncer "$conf/pgbouncer.ini"
