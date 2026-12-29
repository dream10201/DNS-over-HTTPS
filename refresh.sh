#!/bin/bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
tmp=$(mktemp -d .refresh.XXXXXXXX)
trap 'rm -rf -- "$tmp"' EXIT

download() {
    curl -q -fsSL --proto '=https' --compressed --parallel --remove-on-error \
        --retry 2 --max-time 30 --max-filesize 4M "$@"
}

download --fail-early \
    -o "$tmp/curl.md" https://raw.githubusercontent.com/wiki/curl/curl/DNS-over-HTTPS.md \
    -o "$tmp/adguard.md" https://raw.githubusercontent.com/AdguardTeam/KnowledgeBaseDNS/master/docs/general/dns-providers.md \
    -o "$tmp/stamps" https://raw.githubusercontent.com/DNSCrypt/dnscrypt-resolvers/master/v3/public-resolvers.md \
    -o "$tmp/cn.txt" https://raw.githubusercontent.com/Loyalsoldier/geoip/release/text/cn.txt

download \
    -o "$tmp/disposable.txt" https://raw.githubusercontent.com/disposable/public-dns/main/txt/resolvers-doh.txt \
    -o "$tmp/chromium.cc" https://raw.githubusercontent.com/chromium/chromium/main/net/dns/public/doh_provider_entry.cc \
    || echo "部分补充来源下载失败" >&2

python3 -u refresh.py "$tmp"
mv -f -- "$tmp/doh.list" "$tmp/doh.failures.json" .
