import base64
import json
import re
import socket
import subprocess
import sys
from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor
from functools import cache
from html import unescape
from ipaddress import collapse_addresses, ip_address, ip_network
from operator import attrgetter
from pathlib import Path
from urllib.parse import urlsplit

JOBS = 20
FAILURE_LIMIT = 3
CHECK_LINKS = (
    "https://www.google.com/ncr", "https://store.steampowered.com",
    "https://github.com", "https://www.baidu.com",
)
BLOCK_KEYWORDS = ("github", "family", "clear", "clean", "adblock")
BLOCK_SUFFIXES = (
    ".cn", ".xn--fiqs8s", ".xn--fiqz9s", ".alidns.com", ".dns.pub", ".doh.pub",
    ".dnspod.com", ".onedns.net", ".360.net", ".dbankcloud.com", ".huaweicloud.com",
    ".dns.b612.me", ".dns.kxy.ink", ".hshh.org", ".dot.pub", ".dns.imaicool.com", ".www.c-dns.com",
)


def load_cn(path):
    networks = {4: [], 6: []}
    for line in path.read_text().splitlines():
        net = ip_network(line)
        networks[net.version].append(net)
    for version, nets in networks.items():
        networks[version] = list(collapse_addresses(nets))

    def contains(ip):
        if ip.version == 6 and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        nets = networks[ip.version]
        i = bisect_right(nets, ip, key=attrgetter("network_address"))
        return i > 0 and ip in nets[i - 1]

    known = ("223.5.5.5", "223.6.6.6", "1.12.12.12", "120.53.53.53", "182.40.70.12",
             "2400:3200::1", "240e::1")
    if not all(contains(ip_address(addr)) for addr in known):
        raise ValueError("CN 地址库缺失已知网段")
    return contains


def decode_stamp(stamp):
    data = base64.b64decode(stamp + "=" * (-len(stamp) % 4), altchars=b"-_", validate=True)
    pos = 9

    def field(mask=255):
        nonlocal pos
        size = data[pos] & mask
        pos += size + 1
        if pos > len(data):
            raise ValueError("截断的 DNS stamp")
        return data[pos - size:pos]

    address = field().decode()
    while data[pos] & 128:
        field(127)
    field()
    host = field().decode()
    path = field().decode()
    if not host or not path.startswith("/"):
        raise ValueError("无效的 DoH stamp")
    hint = urlsplit("//" + address).hostname
    return "https://" + host + path, ip_address(hint) if hint else None


def optional_urls(path, pattern):
    try:
        urls = set(re.findall(pattern, path.read_text(), re.MULTILINE))
    except (OSError, UnicodeError) as exc:
        print(f"跳过 {path.name}，{exc}", file=sys.stderr)
        return set()
    if not urls:
        print(f"跳过 {path.name}，未提取到 DoH 地址", file=sys.stderr)
    else:
        print(f"{path.name}: {len(urls)}")
    return urls


def candidates(tmp, in_cn, previous):
    table = (tmp / "curl.md").read_text().split("<!-- end of table -->")[0]
    wiki = {url for row in table.splitlines() if row.startswith("|") and row.count("|") >= 3
            for url in re.findall(r"https://[^\s|<>]+", row.split("|")[2])}
    adguard = set(re.findall(
        r"^\s*\|\s*DNS-over-HTTPS\s*\|\s*`(https://[^`\s]+)`",
        (tmp / "adguard.md").read_text(), re.IGNORECASE | re.MULTILINE,
    ))
    stamps, blocked = set(), set()
    for line in (tmp / "stamps").read_text().splitlines():
        if not line.startswith("sdns://Ag"):
            continue
        try:
            url, hint = decode_stamp(line[7:].strip())
            if hint and in_cn(hint):
                blocked.add((urlsplit(url).hostname or "").rstrip("."))
            stamps.add(url)
        except (ValueError, IndexError):
            print("跳过损坏的 DoH stamp", file=sys.stderr)

    for name, urls in (("curl", wiki), ("AdGuard", adguard), ("DNSCrypt", stamps)):
        if not urls:
            raise ValueError(f"{name} 未提取到 DoH 地址")
        print(f"{name}: {len(urls)}")
    disposable = optional_urls(tmp / "disposable.txt", r"^https://\S+$")
    chromium = optional_urls(tmp / "chromium.cc", r'"(https://[^"{}\s]+)(?:\{\?dns\})?",\s*/\*ui_name=')
    raw_urls = wiki | adguard | stamps | disposable | chromium | previous
    return {url for raw in raw_urls if (url := normalize(raw, blocked))}


def normalize(raw, blocked):
    url = unescape(raw)
    if not url.isascii() or re.search(r"[\x00-\x20\x7f\\#]", url):
        return None
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").removesuffix(".")
        port = parts.port
    except ValueError:
        return None
    if parts.scheme != "https" or parts.username is not None or port == 0:
        return None
    if len(host) > 253 or "%" in host:
        return None
    if ":" not in host and not re.fullmatch(r"(?:[a-z0-9-]{1,63}\.)+[a-z0-9-]{1,63}", host):
        return None
    if host in blocked or ("." + host).endswith(BLOCK_SUFFIXES):
        return None
    if any(word in url.lower() for word in BLOCK_KEYWORDS):
        return None
    authority = f"[{host}]" if ":" in host else host
    if port and port != 443:
        authority += f":{port}"
    return parts._replace(netloc=authority, path="" if parts.path == "/" else parts.path).geturl()


@cache
def resolve(host):
    try:
        return (ip_address(host),)
    except ValueError:
        records = socket.getaddrinfo(host + ".", 443, type=socket.SOCK_STREAM)
        return tuple(dict.fromkeys(ip_address(r[4][0]) for r in records))


def check(url, in_cn):
    parts = urlsplit(url)
    host = parts.hostname
    try:
        addresses = resolve(host)
    except OSError:
        return False
    if not addresses:
        return False
    if any(not ip.is_global or ip.is_multicast or in_cn(ip) for ip in addresses):
        return None

    # 目标站的 HTTP 限流不影响 DoH 解析和 TLS 证书验证。
    cmd = ["curl", "-q", "-sI", "--noproxy", "*", "--parallel", "--fail-early", "-m", "9"]
    if ":" not in host:
        ips = ",".join(f"[{ip}]" if ip.version == 6 else str(ip) for ip in addresses)
        cmd += ["--resolve", f"{host}:{parts.port or 443}:{ips}"]
    cmd += ["--doh-url", url, *CHECK_LINKS]
    return subprocess.run(cmd, check=False, stdout=subprocess.DEVNULL).returncode == 0


def refresh(tmp, output):
    in_cn = load_cn(tmp / "cn.txt")
    previous = set(output.read_text().splitlines()) if output.exists() else set()
    state = output.with_suffix(".failures.json")
    counts = json.loads(state.read_text()) if state.exists() else {}
    urls = sorted(candidates(tmp, in_cn, previous))
    available, failures = [], {}
    with ThreadPoolExecutor(JOBS) as pool:
        results = pool.map(lambda url: check(url, in_cn), urls)
        for url, ok in zip(urls, results):
            if ok:
                available.append(url)
            elif ok is False and url in previous:
                count = counts.get(url, 0) + 1
                if count < FAILURE_LIMIT:
                    failures[url] = count
    print(f"候选 {len(urls)}，可用 {len(available)}，暂留 {len(failures)}，上次 {len(previous)}")
    if not available or len(available) * 2 < len(previous):
        raise SystemExit("可用数量异常，保留原列表")
    published = sorted(available + list(failures))
    (tmp / output.name).write_text("".join(url + "\n" for url in published))
    (tmp / state.name).write_text(json.dumps(failures, indent=2) + "\n")


if __name__ == "__main__":
    refresh(Path(sys.argv[1]), Path("doh.list"))
