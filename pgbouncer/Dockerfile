# Connection pooler between ASM3 and a hosted Postgres database (see SHARED_DATABASE.md).
FROM alpine:3.23
RUN apk add --no-cache pgbouncer ca-certificates
COPY entrypoint.sh /usr/local/bin/pgbouncer-entrypoint
RUN chmod 755 /usr/local/bin/pgbouncer-entrypoint
USER nobody
ENTRYPOINT ["/usr/local/bin/pgbouncer-entrypoint"]
