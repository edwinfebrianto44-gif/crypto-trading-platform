#!/usr/bin/env bash
# Diagnose why a host is unreachable: DNS answer, TCP connect, TLS handshake, presented certificate.
#   bash infrastructure/scripts/diag-host.sh api.coingecko.com
# An unexpected certificate issuer means something on the network path intercepts or blocks the connection.
set -uo pipefail
host=${1:?usage: diag-host.sh <hostname>}

echo "== $host"
echo "-- DNS (getent ahosts)"
getent ahosts "$host" | awk '{print $1}' | sort -u | head -n 6
echo "-- curl"
curl -s -o /dev/null --max-time 12 \
  -w 'ip=%{remote_ip} connect=%{time_connect}s http=%{http_code} err=%{errormsg}\n' "https://$host/"
echo "-- certificate presented to this host"
timeout 15 openssl s_client -connect "$host:443" -servername "$host" </dev/null 2>/dev/null \
  | openssl x509 -noout -subject -issuer -dates 2>/dev/null || echo "no certificate received"
