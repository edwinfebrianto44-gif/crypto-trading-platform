# Backup image (docs/BACKUP.md): the TimescaleDB server image, so pg_dump/pg_restore always match the
# server version, plus openssl for the encrypted off-host copy.
FROM timescale/timescaledb:2.32.2-pg16
RUN apk add --no-cache openssl
COPY backup.sh /opt/backup/backup.sh
ENTRYPOINT ["/bin/sh", "/opt/backup/backup.sh"]
CMD ["loop"]
