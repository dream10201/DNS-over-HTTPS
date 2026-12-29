#!/bin/bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
tmp=$(mktemp -d .refresh.XXXXXXXX)
trap 'rm -rf -- "$tmp"' EXIT

curl -q -fsSL --proto '=https' --compressed --parallel --fail-early --retry 2 --max-time 30 --max-filesize 4M \
    -o "$tmp/curl.md" https://raw.githubusercontent.com/wiki/curl/curl/DNS-over-HTTPS.md \
    -o "$tmp/adguard" https://adguard-dns.io/kb/zh-CN/general/dns-providers/ \
    -o "$tmp/stamps" https://raw.githubusercontent.com/DNSCrypt/dnscrypt-resolvers/master/v3/public-resolvers.md \
    -o "$tmp/cn.txt" https://raw.githubusercontent.com/Loyalsoldier/geoip/release/text/cn.txt

python3 refresh.py "$tmp"
mv -f -- "$tmp/doh.list" doh.list
