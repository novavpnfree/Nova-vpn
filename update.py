#!/usr/bin/env python3
# Build a Happ-compatible subscription from public text/Base64/Xray JSON sources.
# Uses only Python stdlib + aiohttp.

import asyncio
import base64
import binascii
import copy
import json
import os
import re
import socket
import ssl
import tempfile
from collections import Counter
from urllib.parse import (
    quote,
    quote_plus,
    urlencode,
    urlsplit,
    urldefrag,
    parse_qs,
    unquote,
)

import aiohttp
from aiohttp_socks import ProxyConnector


SOURCES = [
    # Independently verified public feeds. NOVA still rechecks each selected node.
    ("FastNodes Verified", "https://raw.githubusercontent.com/rtwo2/FastNodes/outputs/sub/verified.txt"),
    ("Morpheus Verified", "https://raw.githubusercontent.com/morpheusadam/v2ray-config/main/subs/bundles/verified.txt"),
    ("Free-Nodes Public", "https://735754647.github.io/Free-Nodes/v2ray.txt"),
    ("NodesRadar V2Ray", "https://radarhub.top/v2ray.txt"),
    ("Firefox Public Feed", "https://raw.githubusercontent.com/firefoxmmx2/v2rayshare_subcription/main/subscription/vray_sub.txt"),
    # User-selected feeds for NOVA.
    ("Pizduk sub", "https://raw.githubusercontent.com/PizdukMod/PizdukVPN/refs/heads/main/sub"),
    ("Pizduk sub.auto", "https://raw.githubusercontent.com/PizdukMod/PizdukVPN/refs/heads/main/sub.auto"),
    ("Zieng2 list universal", "https://hub.mos.ru/zieng2/wl/raw/main/list_universal.txt"),
    ("Pizduk whitelist", "https://raw.githubusercontent.com/PizdukMod/PizdukVPN/refs/heads/main/wl"),
    ("Pizduk whitelist auto2", "https://raw.githubusercontent.com/PizdukMod/PizdukVPN/refs/heads/main/wl.auto2"),
    # Main feeds previously supplied by the user.
    ("VLESSFORU", "https://sub.vlessfo.ru/vlessforu/working_configs.txt"),
    ("Pozor", "https://pozor.bond/sub/8ka8lwpfuf8r"),
    ("Pozor extra", "https://pozor.bond/sub/h4hzbsee53be"),
    ("TGMansion", "https://tgmansion.site/sub/6c93edbc4dd85e1c/all"),
    ("Sevcator", "https://raw.githubusercontent.com/sevcator/5ubscrpt10n/main/protocols/vl.txt"),
    ("V2RayAggregator Eternity", "https://raw.githubusercontent.com/mahdibland/V2RayAggregator/master/Eternity"),
    # Retain the existing public feeds; do not remove previously configured sources.
    ("V2RayAggregator", "https://raw.githubusercontent.com/mahdibland/V2RayAggregator/master/sub/sub_merge.txt"),
    ("NoMoreWalls", "https://raw.githubusercontent.com/peasoft/NoMoreWalls/master/list.txt"),
    ("Free Nodes", "https://raw.githubusercontent.com/free-nodes/v2rayfree/main/sub"),
]


# Direct-routing allowlist: 50 Russian apps/services with important non-RU domains.
# RU TLDs, Russian geosite categories and Russian IP ranges are also bypassed.
RU_APP_DOMAINS = [
    "gosuslugi.ru", "mos.ru", "nalog.gov.ru", "kremlin.ru", "government.ru",
    "cbr.ru", "sberbank.ru", "sberbank.com", "tbank.ru", "tinkoff.ru",
    "vtb.ru", "alfa-bank.ru", "gazprombank.ru", "pochta.ru", "rzd.ru",
    "tutu.ru", "avito.ru", "ozon.ru", "wildberries.ru", "market.yandex.ru",
    "yandex.ru", "yandex.net", "yastatic.net", "yandexcloud.net", "vk.com",
    "vk.ru", "userapi.com", "vkuseraudio.net", "ok.ru", "mail.ru",
    "cloud.mail.ru", "mycdn.me", "rutube.ru", "kinopoisk.ru", "ivi.ru",
    "start.ru", "okko.tv", "kion.ru", "2gis.ru", "2gis.com",
    "hh.ru", "superjob.ru", "rabota.ru", "dns-shop.ru", "citilink.ru",
    "mvideo.ru", "eldorado.ru", "magnit.ru", "vkusvill.ru", "lenta.com",
]
RU_BYPASS_DOMAINS = [
    "geosite:category-ru",
    "geosite:category-gov-ru",
    "geosite:yandex",
    "geosite:vk",
    "geosite:mailru",
    "domain:ru",
    "domain:su",
    "domain:xn--p1ai",
    "domain:xn--p1acf",
] + ["domain:" + domain for domain in RU_APP_DOMAINS]

SCHEMES = ("vless://", "vmess://", "trojan://", "hysteria2://", "hy2://", "ss://", "socks://")
MAX_SOURCE_BYTES = 12 * 1024 * 1024
# Happ considers every configured public feed, but only after current-run verification.
HAPP_SOURCE_NAMES = tuple(name for name, _url in SOURCES)
HAPP_REQUIRED_SOURCE_NAMES = (
    "Pizduk sub",
    "VLESSFORU",
    "Pozor",
)
BS_EXTRA_SOURCE_NAMES = (
    "VLESSFORU",
    "Pizduk whitelist",
    "Pizduk whitelist auto2",
    "V2RayAggregator",
    "NoMoreWalls",
    "Pozor extra",
    "TGMansion",
)
MAX_NODES = 60
MIN_NODES_TO_PUBLISH = 20
MAX_HAPP_NODES = 300
MAX_PROXY_LATENCY_MS = 2000.0
MIN_BS_SUBSCRIPTION_NODES = 40
MAX_BS_SUBSCRIPTION_NODES = 300
MAX_LIVENESS_CHECKS = 3500
LIVE_CHECK_CONCURRENCY = 100
LIVE_CHECK_TIMEOUT = 3.5
DEEP_CHECK_CONCURRENCY = 24
DEEP_CHECK_TIMEOUT = 7.0
DEEP_CHECK_LIMITS = {
    "FastNodes Verified": 250,
    "Morpheus Verified": 180,
    "Free-Nodes Public": 100,
    "NodesRadar V2Ray": 80,
    "Firefox Public Feed": 60,
    "Pizduk sub": 12,
    "Pizduk sub auto2": 10,
    "Pizduk whitelist": 8,
    "Pizduk whitelist auto2": 8,
    # Verify up to the BS publication cap so the complete feed can be used there.
    "VLESSFORU": MAX_BS_SUBSCRIPTION_NODES,
    "Pozor": 10,
    "Pozor extra": 8,
    "TGMansion": 8,
    "Sevcator": 8,
    "V2RayAggregator Eternity": 8,
    "V2RayAggregator": 8,
    "NoMoreWalls": 8,
    "Free Nodes": 8,
}
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=50, connect=12, sock_read=40)
USER_AGENT = "NOVA-Happ-Subscription-Builder/2.3"
JSON_STATS = Counter()
LIVE_LATENCY_BY_KEY = {}
LIVE_PROXY_LATENCY_BY_KEY = {}


HEADER = """#profile-title: 🎄NOVA VPN🎄
#profile-update-interval: 1
#subscription-autoconnect: 1
#subscription-autoconnect-type: lowestdelay
#subscriptions-sort-type: ping
#autoswitch-on-wifi: switch
"""


def b64decode_text(value):
    """Decode standard or URL-safe Base64 text; return None on failure."""
    compact = re.sub(r"\s+", "", value)
    if not compact or not re.fullmatch(r"[A-Za-z0-9_+/=-]+", compact):
        return None
    compact += "=" * ((4 - len(compact) % 4) % 4)
    try:
        raw = base64.urlsafe_b64decode(compact.encode("ascii"))
        decoded = raw.decode("utf-8-sig")
        if not decoded or "\x00" in decoded:
            return None
        return decoded
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return None


def valid_port(value):
    try:
        port = int(value)
        return 1 <= port <= 65535
    except (TypeError, ValueError):
        return False


def valid_share_link(link):
    """Validate the endpoint without rejecting valid custom-scheme URI details."""
    if not isinstance(link, str) or len(link) > 12000:
        return False
    link = link.strip().lstrip("\ufeff")
    if "://" not in link:
        return False

    scheme, rest = link.split("://", 1)
    scheme = scheme.lower()
    if scheme not in ("vless", "vmess", "trojan", "hysteria2", "hy2", "ss", "socks"):
        return False

    if scheme == "vmess":
        payload = rest.split("#", 1)[0].split("?", 1)[0]
        decoded = b64decode_text(payload)
        if not decoded:
            return False
        try:
            obj = json.loads(decoded)
            return bool(
                isinstance(obj, dict)
                and obj.get("add")
                and obj.get("id")
                and valid_port(obj.get("port"))
            )
        except (ValueError, TypeError):
            return False

    authority = rest.split("?", 1)[0].split("#", 1)[0].split("/", 1)[0]
    if scheme in ("ss", "socks") and "@" not in authority:
        decoded = b64decode_text(authority)
        if decoded and "@" in decoded:
            authority = decoded.rsplit("@", 1)[1]

    if "@" in authority:
        auth, endpoint = authority.rsplit("@", 1)
        if scheme != "socks" and not auth:
            return False
    else:
        endpoint = authority
        if scheme in ("vless", "trojan", "hysteria2", "hy2"):
            return False

    match = re.match(r"^(.+):(\d+)$", endpoint)
    if not match:
        return False
    host = match.group(1)
    if not host or (":" in host and not (host.startswith("[") and host.endswith("]"))):
        return False
    return valid_port(match.group(2))
def normalize_link_key(link):
    """Ignore display names and query ordering when removing duplicates."""
    without_fragment = urldefrag(link.strip()).url
    try:
        p = urlsplit(without_fragment)
        query = sorted(p.query.split("&")) if p.query else []
        return (p.scheme.lower(), p.netloc, p.path, tuple(query))
    except ValueError:
        return without_fragment


def host_for_uri(host):
    host = str(host or "").strip()
    if ":" in host and not host.startswith("["):
        return "[" + host + "]"
    return host


def make_query(items):
    filtered = [(str(k), str(v)) for k, v in items if v is not None and v != ""]
    return urlencode(filtered, doseq=True, quote_via=quote, safe="")


def xray_transport_params(stream):
    """Translate common Xray transport settings into URI query parameters."""
    net = str(stream.get("network") or "tcp").lower()
    params = [("type", net)]
    settings = stream.get(net + "Settings") or {}

    if net == "tcp":
        header = settings.get("header") or {}
        if header.get("type") and header.get("type") != "none":
            params.append(("headerType", header.get("type")))
            request = header.get("request") or {}
            headers = request.get("headers") or {}
            host = headers.get("Host") or headers.get("host")
            if isinstance(host, list):
                host = ",".join(str(x) for x in host)
            if host:
                params.append(("host", host))
            path = request.get("path")
            if isinstance(path, list):
                path = path[0] if path else ""
            if path:
                params.append(("path", path))

    elif net == "ws":
        if settings.get("path"):
            params.append(("path", settings.get("path")))
        headers = settings.get("headers") or {}
        host = headers.get("Host") or headers.get("host") or settings.get("host")
        if host:
            params.append(("host", host))

    elif net == "grpc":
        if settings.get("serviceName"):
            params.append(("serviceName", settings.get("serviceName")))
        if settings.get("authority"):
            params.append(("authority", settings.get("authority")))
        if settings.get("multiMode"):
            params.append(("mode", "multi"))

    elif net in ("xhttp", "splithttp"):
        if settings.get("path"):
            params.append(("path", settings.get("path")))
        if settings.get("host"):
            params.append(("host", settings.get("host")))
        if settings.get("mode"):
            params.append(("mode", settings.get("mode")))
        if settings.get("extra"):
            params.append(("extra", json.dumps(settings["extra"], separators=(",", ":"), ensure_ascii=False)))

    elif net == "httpupgrade":
        if settings.get("path"):
            params.append(("path", settings.get("path")))
        if settings.get("host"):
            params.append(("host", settings.get("host")))

    return params


def xray_security_params(stream):
    params = []
    security = str(stream.get("security") or "none").lower()

    if security == "tls":
        tls = stream.get("tlsSettings") or {}
        params.append(("security", "tls"))
        if tls.get("serverName"):
            params.append(("sni", tls.get("serverName")))
        if tls.get("fingerprint"):
            params.append(("fp", tls.get("fingerprint")))
        alpn = tls.get("alpn")
        if isinstance(alpn, list) and alpn:
            params.append(("alpn", ",".join(str(x) for x in alpn)))
        if tls.get("allowInsecure") is True:
            params.append(("allowInsecure", "1"))

    elif security == "reality":
        reality = stream.get("realitySettings") or {}
        params.append(("security", "reality"))
        if reality.get("serverName"):
            params.append(("sni", reality.get("serverName")))
        if reality.get("fingerprint"):
            params.append(("fp", reality.get("fingerprint")))
        if reality.get("publicKey"):
            params.append(("pbk", reality.get("publicKey")))
        if reality.get("shortId"):
            params.append(("sid", reality.get("shortId")))
        if reality.get("spiderX"):
            params.append(("spx", reality.get("spiderX")))

    return params


def xray_outbound_to_links(outbound, index=0):
    """Convert common Xray outbound objects into Happ URI records."""
    if not isinstance(outbound, dict):
        return []

    proto = str(outbound.get("protocol") or "").lower()
    settings = outbound.get("settings") or {}
    stream = outbound.get("streamSettings") or {}
    tag = str(outbound.get("tag") or ("Xray-" + str(index)))
    tag = tag[:55]

    if proto in ("vless", "vmess"):
        servers = settings.get("vnext") or []
        links = []

        for server in servers:
            address = server.get("address")
            port = server.get("port")
            if not address or not valid_port(port):
                continue

            for user in (server.get("users") or []):
                user_id = user.get("id")
                if not user_id:
                    continue

                if proto == "vless":
                    params = [("encryption", user.get("encryption") or "none")]
                    if user.get("flow"):
                        params.append(("flow", user.get("flow")))
                    params.extend(xray_security_params(stream))
                    params.extend(xray_transport_params(stream))
                    query = make_query(params)
                    authority = quote(str(user_id), safe="") + "@" + host_for_uri(address) + ":" + str(int(port))
                    link = "vless://" + authority + ("?" + query if query else "") + "#" + quote(tag, safe=" -_.()[]")
                    if valid_share_link(link):
                        links.append(link)

                else:
                    # VMess share-link JSON format.
                    net = str(stream.get("network") or "tcp").lower()
                    tls = stream.get("tlsSettings") or {}
                    vm = {
                        "v": "2",
                        "ps": tag,
                        "add": str(address),
                        "port": str(port),
                        "id": str(user_id),
                        "aid": str(user.get("alterId", 0)),
                        "scy": str(user.get("security") or "auto"),
                        "net": net,
                        "type": "none",
                        "host": "",
                        "path": "",
                        "tls": "tls" if stream.get("security") == "tls" else "",
                        "sni": tls.get("serverName", ""),
                        "fp": tls.get("fingerprint", ""),
                    }
                    vm.update({k: v for k, v in {
                        "alpn": ",".join(tls.get("alpn", [])) if isinstance(tls.get("alpn"), list) else "",
                    }.items() if v})
                    transport = dict(xray_transport_params(stream))
                    vm["type"] = transport.get("headerType", "none")
                    vm["host"] = transport.get("host", "")
                    vm["path"] = transport.get("path", "")
                    payload = base64.b64encode(
                        json.dumps(vm, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
                    ).decode("ascii")
                    link = "vmess://" + payload
                    if valid_share_link(link):
                        links.append(link)

        return links

    if proto == "trojan":
        links = []
        for server in (settings.get("servers") or []):
            address, port, password = server.get("address"), server.get("port"), server.get("password")
            if not address or not valid_port(port) or not password:
                continue
            params = xray_security_params(stream) + xray_transport_params(stream)
            query = make_query(params)
            authority = quote(str(password), safe="") + "@" + host_for_uri(address) + ":" + str(int(port))
            link = "trojan://" + authority + ("?" + query if query else "") + "#" + quote(tag, safe=" -_.()[]")
            if valid_share_link(link):
                links.append(link)
        return links

    if proto in ("hysteria", "hysteria2"):
        address = settings.get("address")
        port = settings.get("port")
        hs = stream.get("hysteriaSettings") or {}
        tls = stream.get("tlsSettings") or {}
        auth = hs.get("auth") or settings.get("password") or settings.get("auth")
        if not address or not valid_port(port) or not auth:
            return []

        params = []
        if tls.get("serverName"):
            params.append(("sni", tls.get("serverName")))
        if isinstance(tls.get("alpn"), list) and tls["alpn"]:
            params.append(("alpn", ",".join(str(x) for x in tls["alpn"])))
        if tls.get("allowInsecure") is True:
            params.append(("insecure", "1"))

        masks = hs.get("udpmask") or []
        for mask in masks:
            if str(mask.get("type", "")).lower() == "salamander":
                password = (mask.get("settings") or {}).get("password")
                if password:
                    params.extend([("obfs", "salamander"), ("obfs-password", password)])
                break

        query = make_query(params)
        authority = quote(str(auth), safe="") + "@" + host_for_uri(address) + ":" + str(int(port))
        link = "hy2://" + authority + ("?" + query if query else "") + "#" + quote(tag, safe=" -_.()[]")
        return [link] if valid_share_link(link) else []

    if proto == "socks":
        links = []
        for server in (settings.get("servers") or []):
            address, port = server.get("address"), server.get("port")
            if not address or not valid_port(port):
                continue
            users = server.get("users") or []
            selected_users = users[:1] if users else [None]
            for user in selected_users:
                auth = ""
                if isinstance(user, dict):
                    username = quote(str(user.get("user") or ""), safe="")
                    password = quote(str(user.get("pass") or ""), safe="")
                    if username or password:
                        auth = username + ":" + password + "@"
                link = "socks://" + auth + host_for_uri(address) + ":" + str(int(port)) + "#" + quote(tag, safe=" -_.()[]")
                if valid_share_link(link):
                    links.append(link)
        return links

    if proto == "shadowsocks":
        links = []
        for server in (settings.get("servers") or []):
            address, port = server.get("address"), server.get("port")
            method, password = server.get("method"), server.get("password")
            if not address or not valid_port(port) or not method or password is None:
                continue
            userinfo = base64.urlsafe_b64encode(
                (str(method) + ":" + str(password)).encode("utf-8")
            ).decode("ascii").rstrip("=")
            link = "ss://" + userinfo + "@" + host_for_uri(address) + ":" + str(int(port)) + "#" + quote(tag, safe=" -_.()[]")
            if valid_share_link(link):
                links.append(link)
        return links

    return []


def walk_json(value):
    """Yield links from Xray JSON while isolating malformed individual outbounds."""
    if isinstance(value, list):
        for item in value:
            yield from walk_json(item)
        return
    if not isinstance(value, dict):
        return

    if isinstance(value.get("outbounds"), list):
        JSON_STATS["config_objects"] += 1
        for index, outbound in enumerate(value["outbounds"]):
            proto = str((outbound or {}).get("protocol") or "unknown").lower() if isinstance(outbound, dict) else "unknown"
            JSON_STATS["outbounds_" + proto] += 1
            try:
                links = xray_outbound_to_links(outbound, index)
                if links:
                    JSON_STATS["converted_links"] += len(links)
                elif proto in ("vless", "vmess", "trojan", "hysteria", "hysteria2", "shadowsocks"):
                    JSON_STATS["unconverted_supported"] += 1
                yield from links
            except Exception as exc:
                JSON_STATS["conversion_errors"] += 1
                if JSON_STATS["conversion_errors"] <= 5:
                    print("[JSON] skipped malformed outbound: " + type(exc).__name__)

    for key in ("configs", "items", "data", "proxies"):
        nested = value.get(key)
        if isinstance(nested, (dict, list)):
            yield from walk_json(nested)
def parse_payload(text, depth=0):
    """Read JSON, plain URI lines, and nested Base64 subscription bodies."""
    found = []
    if depth > 4:
        return found
    text = (text or "").lstrip("\ufeff").strip()
    if not text:
        return found

    if text.startswith("{") or text.startswith("["):
        try:
            obj = json.loads(text)
            found.extend(walk_json(obj))
            if isinstance(obj, list):
                for item in obj:
                    if isinstance(item, str) and item.startswith(SCHEMES):
                        found.append(item.strip())
        except (json.JSONDecodeError, TypeError, ValueError) as exc:
            print("[JSON] document parse failed: " + type(exc).__name__)

    for raw_line in text.splitlines():
        line = raw_line.strip().lstrip("\ufeff").strip(" \t\r\n\"',")
        if not line:
            continue
        if line.startswith(SCHEMES):
            found.append(line)
            continue
        if len(line) >= 40 and re.fullmatch(r"[A-Za-z0-9_+/=-]+", line):
            decoded = b64decode_text(line)
            if decoded and decoded != line:
                found.extend(parse_payload(decoded, depth + 1))

    if not found and depth < 4 and "://" not in text and len(text) >= 80:
        decoded = b64decode_text(text)
        if decoded and decoded != text:
            found.extend(parse_payload(decoded, depth + 1))
    return found
async def fetch_source(session, semaphore, name, url):
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/plain,application/json,*/*",
        "Cache-Control": "no-cache, no-store, max-age=0",
        "Pragma": "no-cache",
    }
    async with semaphore:
        for attempt in range(3):
            try:
                async with session.get(url, headers=headers) as response:
                    if response.status == 200:
                        if response.content_length and response.content_length > MAX_SOURCE_BYTES:
                            return name, None, "response too large"
                        raw = await response.read()
                        if len(raw) > MAX_SOURCE_BYTES:
                            return name, None, "response too large"
                        return name, raw.decode("utf-8-sig", errors="replace"), None
                    error = "HTTP " + str(response.status)
                    if response.status < 500:
                        return name, None, error
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                error = type(exc).__name__
            if attempt < 2:
                await asyncio.sleep(1.5 * (attempt + 1))
        return name, None, error or "fetch failed"



NODE_PROTOCOLS = {"vless", "vmess", "trojan", "hysteria", "hysteria2", "shadowsocks", "socks"}


def xray_node_identity(outbound):
    """Stable identity for deduplicating Xray outbound nodes."""
    if not isinstance(outbound, dict):
        return None
    protocol = str(outbound.get("protocol") or "").lower()
    settings = outbound.get("settings") or {}
    stream = outbound.get("streamSettings") or {}

    address = port = credential = ""
    if protocol in ("vless", "vmess"):
        servers = settings.get("vnext") or []
        if not servers:
            return None
        server = servers[0]
        users = server.get("users") or []
        if not users:
            return None
        user = users[0]
        address, port, credential = server.get("address"), server.get("port"), user.get("id")
    elif protocol in ("hysteria", "hysteria2"):
        address = settings.get("address")
        port = settings.get("port")
        hs = stream.get("hysteriaSettings") or {}
        credential = hs.get("auth") or settings.get("auth") or settings.get("password")
    else:
        servers = settings.get("servers") or []
        if not servers:
            return None
        server = servers[0]
        address, port = server.get("address"), server.get("port")
        credential = server.get("password")
        if protocol == "shadowsocks":
            credential = str(server.get("method") or "") + ":" + str(credential or "")
        elif protocol == "socks":
            # SOCKS may be configured without authentication.
            credential = json.dumps(server.get("users") or [], sort_keys=True, separators=(",", ":"))

    if not address or not valid_port(port) or not credential:
        return None

    tls = stream.get("tlsSettings") or {}
    reality = stream.get("realitySettings") or {}
    return (
        protocol, str(address).lower(), str(int(port)), str(credential),
        str(stream.get("network") or ""), str(stream.get("security") or ""),
        str(tls.get("serverName") or reality.get("serverName") or ""),
        str(reality.get("publicKey") or ""),
        str((stream.get("xhttpSettings") or {}).get("path") or
            (stream.get("wsSettings") or {}).get("path") or
            (stream.get("grpcSettings") or {}).get("serviceName") or ""),
    )


def extract_xray_node_pool(text):
    """Get fresh server outbounds from the upstream Xray JSON, not its routing profile."""
    try:
        payload = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        print("[Xray profiles] source is not valid JSON")
        return []

    configs = payload if isinstance(payload, list) else [payload]
    source_config = next(
        (item for item in configs
         if isinstance(item, dict) and "Все" in str(item.get("remarks") or "")),
        next((item for item in configs if isinstance(item, dict) and isinstance(item.get("outbounds"), list)), None),
    )
    if not isinstance(source_config, dict):
        print("[Xray profiles] no config with outbounds found")
        return []

    pool = []
    seen = set()
    for outbound in source_config.get("outbounds") or []:
        if not isinstance(outbound, dict):
            continue
        protocol = str(outbound.get("protocol") or "").lower()
        if protocol not in NODE_PROTOCOLS:
            continue
        identity = xray_node_identity(outbound)
        if identity is None or identity in seen:
            continue

        stream = outbound.get("streamSettings") or {}
        network = str(stream.get("network") or "tcp").lower()
        security = str(stream.get("security") or "none").lower()

        if protocol in ("vless", "vmess") and network not in (
            "tcp", "raw", "ws", "grpc", "xhttp", "splithttp", "httpupgrade"
        ):
            continue
        if security not in ("none", "tls", "reality"):
            continue

        seen.add(identity)
        pool.append(copy.deepcopy(outbound))

    print("[Xray profiles] fresh unique node pool: " + str(len(pool)))
    return pool


def is_cross_platform_xray_node(outbound):
    """Keep profiles to broadly supported Xray protocols/transports.

    Hysteria2 and XHTTP are valid in recent cores, but they are not a safe
    common denominator across older mobile/desktop client builds.
    """
    if not isinstance(outbound, dict):
        return False

    protocol = str(outbound.get("protocol") or "").lower()
    stream = outbound.get("streamSettings") or {}
    network = str(stream.get("network") or "tcp").lower()
    security = str(stream.get("security") or "none").lower()

    if protocol in ("shadowsocks", "socks"):
        return network in ("", "tcp", "raw")

    if protocol not in ("vless", "vmess", "trojan"):
        return False
    if network not in ("tcp", "raw", "ws", "grpc"):
        return False

    if protocol == "vless":
        if security == "reality":
            reality = stream.get("realitySettings") or {}
            if network not in ("tcp", "raw", "grpc"):
                return False
            if not reality.get("publicKey") or not reality.get("serverName"):
                return False
        elif security == "tls":
            pass
        else:
            # Public VLESS endpoints without TLS/REALITY are frequently
            # rejected by current Xray cores and are not a stable default.
            return False

    elif protocol == "trojan":
        if security != "tls":
            return False

    elif protocol == "vmess":
        if security not in ("none", "tls"):
            return False

    return True


def categorize_xray_node(outbound):
    protocol = str(outbound.get("protocol") or "").lower()
    stream = outbound.get("streamSettings") or {}
    network = str(stream.get("network") or "").lower()
    security = str(stream.get("security") or "").lower()

    if protocol == "vless" and network == "ws" and security == "tls":
        return "cdn"
    if protocol == "vless" and security == "reality":
        return "reality"
    if protocol in ("hysteria", "hysteria2"):
        return "hysteria"
    return "other"


def select_xray_nodes(pool, quotas):
    """Pick the lowest-latency live nodes while preserving category quotas."""
    buckets = {"cdn": [], "reality": [], "hysteria": [], "other": []}
    for node in pool:
        buckets[categorize_xray_node(node)].append(node)

    # TCP/ TLS probes provide measured connect latency. UDP/QUIC nodes have no
    # comparable measurement and are placed after measured nodes in their bucket.
    for bucket in buckets.values():
        bucket.sort(key=lambda node: float(node.get("_nova_latency_ms", 1e9)))

    selected = []
    used = set()
    for category in ("cdn", "reality", "hysteria", "other"):
        for node in buckets[category][:quotas.get(category, 0)]:
            identity = xray_node_identity(node)
            if identity and identity not in used:
                used.add(identity)
                selected.append((category, copy.deepcopy(node)))

    # Fill short categories from the globally fastest remaining nodes.
    # This avoids accidentally favoring whichever subscription is listed first.
    target = sum(quotas.values())
    if len(selected) < target:
        remaining = []
        for node in pool:
            identity = xray_node_identity(node)
            if identity and identity not in used:
                remaining.append(node)
        remaining.sort(
            key=lambda node: float(node.get("_nova_latency_ms", 1e9))
        )
        for node in remaining:
            identity = xray_node_identity(node)
            if identity and identity not in used:
                used.add(identity)
                selected.append((categorize_xray_node(node), copy.deepcopy(node)))
                if len(selected) >= target:
                    break

    return selected


def validate_generated_xray_profile(config):
    """Catch broken tags and routing references before publishing a profile."""
    errors = []
    outbounds = config.get("outbounds") or []
    inbounds = config.get("inbounds") or []
    outbound_tags = [str(item.get("tag") or "") for item in outbounds]
    inbound_tags = {str(item.get("tag") or "") for item in inbounds}

    if len(outbound_tags) != len(set(outbound_tags)):
        errors.append("duplicate outbound tags")
    known_outbounds = set(outbound_tags)

    routing = config.get("routing") or {}
    routing_rules = routing.get("rules") or []
    balancers = routing.get("balancers") or []
    balancer_tags = {str(item.get("tag") or "") for item in balancers}

    # Guard the Russian direct-route feature against accidental regressions.
    direct_domain_values = set()
    direct_ip_values = set()
    direct_domain_index = None
    direct_ip_index = None
    catchall_index = None
    for index, rule in enumerate(routing_rules):
        if not isinstance(rule, dict):
            continue
        if rule.get("outboundTag") == "direct":
            domains = rule.get("domain") or []
            ips = rule.get("ip") or []
            if isinstance(domains, str):
                domains = [domains]
            if isinstance(ips, str):
                ips = [ips]
            if domains:
                direct_domain_values.update(str(value) for value in domains)
                direct_domain_index = index
            if ips:
                direct_ip_values.update(str(value) for value in ips)
                direct_ip_index = index
        if rule.get("network") == "tcp,udp" and rule.get("balancerTag"):
            catchall_index = index

    for required_domain in (
        "geosite:private", "geosite:category-ru",
        "geosite:category-gov-ru", "domain:gosuslugi.ru", "domain:mos.ru",
    ):
        if required_domain not in direct_domain_values:
            errors.append("missing Russian/private direct domain " + required_domain)
    for required_ip in ("geoip:private", "geoip:ru"):
        if required_ip not in direct_ip_values:
            errors.append("missing direct IP rule " + required_ip)
    if catchall_index is not None:
        if direct_domain_index is None or direct_domain_index > catchall_index:
            errors.append("Russian/private domain direct rule must precede proxy catch-all")
        if direct_ip_index is None or direct_ip_index > catchall_index:
            errors.append("Russian/private IP direct rule must precede proxy catch-all")

    dns_servers = (config.get("dns") or {}).get("servers") or []
    ru_dns = next((
        server for server in dns_servers
        if isinstance(server, dict) and server.get("address") == "77.88.8.8"
    ), None)
    if not ru_dns:
        errors.append("missing Russian DNS server 77.88.8.8")
    else:
        ru_dns_domains = ru_dns.get("domains") or []
        if isinstance(ru_dns_domains, str):
            ru_dns_domains = [ru_dns_domains]
        for required_domain in ("domain:gosuslugi.ru", "domain:mos.ru"):
            if required_domain not in ru_dns_domains:
                errors.append("Russian DNS missing " + required_domain)
        if ru_dns.get("skipFallback") is not True:
            errors.append("Russian DNS must set skipFallback=true")

    for balancer in balancers:
        tag = str(balancer.get("tag") or "")
        selector = balancer.get("selector") or []
        matched = [out_tag for out_tag in outbound_tags
                   if any(out_tag.startswith(str(prefix)) for prefix in selector)]
        if not matched:
            errors.append("balancer " + tag + " has no matching outbound")
        fallback = balancer.get("fallbackTag")
        if fallback and fallback not in known_outbounds:
            errors.append("balancer " + tag + " has missing fallback " + str(fallback))

    for rule in routing.get("rules") or []:
        target = rule.get("outboundTag")
        if target and target not in known_outbounds:
            errors.append("routing rule has missing outbound " + str(target))
        target = rule.get("balancerTag")
        if target and target not in balancer_tags:
            errors.append("routing rule has missing balancer " + str(target))
        inbound = rule.get("inboundTag") or []
        if isinstance(inbound, str):
            inbound = [inbound]
        for inbound_tag in inbound:
            if inbound_tag not in inbound_tags:
                errors.append("routing rule has missing inbound " + str(inbound_tag))

    for outbound in outbounds:
        if str(outbound.get("protocol") or "").lower() == "loopback":
            loop = (outbound.get("settings") or {}).get("inboundTag")
            if loop and loop not in inbound_tags:
                errors.append("loopback " + str(outbound.get("tag")) +
                              " targets missing inbound " + str(loop))

    observatory = config.get("observatory") or config.get("burstObservatory") or {}
    selectors = observatory.get("subjectSelector") or []
    if selectors and not any(
        any(tag.startswith(str(prefix)) for prefix in selectors)
        for tag in outbound_tags
    ):
        errors.append("observatory selector matches no outbound")

    return errors



def ensure_ru_bypass_rules(rules):
    """Place Russian app/site domain and IP direct rules before the proxy catch-all."""
    preserved = []
    existing_domains = []
    existing_ips = []

    for rule in rules or []:
        if not isinstance(rule, dict):
            preserved.append(rule)
            continue

        if rule.get("outboundTag") == "direct" and (
            "domain" in rule or "ip" in rule
        ):
            domains = rule.get("domain") or []
            ips = rule.get("ip") or []
            if isinstance(domains, str):
                domains = [domains]
            if isinstance(ips, str):
                ips = [ips]
            existing_domains.extend(str(value) for value in domains if value)
            existing_ips.extend(str(value) for value in ips if value)
            continue

        preserved.append(rule)

    domains = list(dict.fromkeys(
        ["geosite:private"] + existing_domains + RU_BYPASS_DOMAINS
    ))
    ips = list(dict.fromkeys(
        existing_ips + ["geoip:private", "geoip:ru"]
    ))

    # Keep existing block/other specific rules first, but always bypass Russia
    # before the final catch-all that sends the rest through AUTO/BS AUTO.
    route_index = next(
        (
            index for index, rule in enumerate(preserved)
            if isinstance(rule, dict)
            and rule.get("network") == "tcp,udp"
            and (rule.get("balancerTag") or
                 rule.get("outboundTag") in ("auto", "bs-auto"))
        ),
        len(preserved),
    )
    direct_rules = [
        {"type": "field", "domain": domains, "outboundTag": "direct"},
        {"type": "field", "ip": ips, "outboundTag": "direct"},
    ]
    preserved[route_index:route_index] = direct_rules
    return preserved


def ensure_ru_dns_servers(dns_config):
    """Resolve Russian services through the configured Russian DNS resolver."""
    dns_config = copy.deepcopy(dns_config or {})
    servers = dns_config.get("servers") or []
    if not isinstance(servers, list):
        return dns_config

    ru_server = None
    remaining = []
    existing_domains = []
    for server in servers:
        if isinstance(server, dict) and server.get("address") == "77.88.8.8":
            if ru_server is None:
                ru_server = copy.deepcopy(server)
            server_domains = server.get("domains") or []
            if isinstance(server_domains, str):
                server_domains = [server_domains]
            existing_domains.extend(str(value) for value in server_domains if value)
        else:
            remaining.append(server)

    if ru_server is None:
        ru_server = {"address": "77.88.8.8"}

    ru_server["domains"] = list(dict.fromkeys(
        existing_domains + RU_BYPASS_DOMAINS
    ))
    ru_server["skipFallback"] = True
    dns_config["servers"] = [ru_server] + remaining
    dns_config.setdefault("queryStrategy", "UseIPv4")
    return dns_config


def refresh_json_profile(path, remarks, tag_prefix, selected, profile_kind):
    """Replace only server outbounds; preserve DNS, routing, inbounds and policies."""
    try:
        with open(path, "r", encoding="utf-8") as source_file:
            config = json.load(source_file)
    except (OSError, json.JSONDecodeError) as exc:
        print("[Xray profiles] cannot read " + path + ": " + type(exc).__name__)
        return False

    if not isinstance(config, dict) or not isinstance(config.get("outbounds"), list):
        print("[Xray profiles] invalid template: " + path)
        return False

    if len(selected) < 5:
        print("[Xray profiles] not enough fresh nodes for " + path)
        return False

    new_nodes = []
    all_tags = []
    cdn_tags = []
    fast_tags = []
    fallback_tag = None
    fallback_latency = float("inf")
    for index, (category, outbound) in enumerate(selected, start=1):
        try:
            measured_latency = float(outbound.pop("_nova_latency_ms", 1e9))
        except (TypeError, ValueError):
            measured_latency = 1e9
        base_tag = ("p-" + str(index).zfill(2)) if tag_prefix == "p-" else ("S" + str(index).zfill(3))
        # Keep a readable server label instead of publishing anonymous p-01/S001 names.
        label = str(outbound.pop("_nova_name", "") or "").strip()
        label = re.sub(r"[\x00-\x1f\x7f]+", " ", label)
        label = re.sub(r"\s+", " ", label).strip(" .-_")
        if not label or label.lower() in ("unknown", "none", "n/a", "na"):
            label = "Server " + str(index)
        label = label[:56]
        tag = base_tag + " · " + label
        outbound["tag"] = tag
        new_nodes.append(outbound)
        if measured_latency < fallback_latency:
            fallback_latency = measured_latency
            fallback_tag = tag
        all_tags.append(tag)
        if category == "cdn":
            cdn_tags.append(tag)
        else:
            fast_tags.append(tag)

    if fallback_tag is None and new_nodes:
        fallback_tag = new_nodes[0]["tag"]

    # Preserve every non-server outbound (direct, block, loopback, etc.).
    preserved = [
        copy.deepcopy(item)
        for item in config["outbounds"]
        if str(item.get("protocol") or "").lower() not in NODE_PROTOCOLS
    ]
    config["outbounds"] = new_nodes + preserved
    config["remarks"] = remarks

    routing = config.get("routing") or {}
    routing_rules = routing.get("rules") or []

    if profile_kind == "bs":
        # Older BS templates routed through a loopback to a missing cdn-tier
        # inbound. Replace that design with one direct leastPing balancer.
        config["outbounds"] = [
            item for item in config["outbounds"]
            if not (str(item.get("protocol") or "").lower() == "loopback"
                    and str(item.get("tag") or "") == "to-cdn")
        ]
        clean_rules = []
        for rule in routing_rules:
            inbound_tags = rule.get("inboundTag") or []
            if isinstance(inbound_tags, str):
                inbound_tags = [inbound_tags]
            if "cdn-tier" in inbound_tags:
                continue
            if rule.get("balancerTag") in ("fast", "cdn", "auto"):
                rule["balancerTag"] = "bs-auto"
            clean_rules.append(rule)
        routing_rules = clean_rules
        if not any(rule.get("balancerTag") == "bs-auto"
                   and rule.get("network") == "tcp,udp"
                   for rule in routing_rules):
            routing_rules.append({
                "type": "field",
                "network": "tcp,udp",
                "balancerTag": "bs-auto",
            })
        routing["rules"] = routing_rules
        routing["balancers"] = [{
            "tag": "bs-auto",
            "selector": ["S"],
            "strategy": {"type": "leastPing"},
            "fallbackTag": fallback_tag,
        }]
        observatory = config.get("observatory") or {}
        observatory["subjectSelector"] = ["S"]
        observatory["probeUrl"] = "https://cp.cloudflare.com/generate_204"
        observatory["probeInterval"] = "30s"
        observatory["enableConcurrency"] = True
        config["observatory"] = observatory
    else:
        routing["balancers"] = [{
            "tag": "auto",
            "selector": ["p-"],
            "strategy": {"type": "leastPing"},
            "fallbackTag": fallback_tag,
        }]
        for rule in routing_rules:
            if rule.get("balancerTag") == "auto":
                rule["balancerTag"] = "auto"
        if not any(rule.get("balancerTag") == "auto"
                   and rule.get("network") == "tcp,udp"
                   for rule in routing_rules):
            routing_rules.append({
                "type": "field",
                "network": "tcp,udp",
                "balancerTag": "auto",
            })
        routing["rules"] = routing_rules
        observatory = config.get("observatory") or {}
        observatory["subjectSelector"] = ["p-"]
        observatory["probeUrl"] = "https://cp.cloudflare.com/generate_204"
        observatory["probeInterval"] = "30s"
        observatory["enableConcurrency"] = True
        config["observatory"] = observatory
        config.pop("burstObservatory", None)

    routing["rules"] = ensure_ru_bypass_rules(routing_rules)
    config["dns"] = ensure_ru_dns_servers(config.get("dns"))
    config["routing"] = routing

    errors = validate_generated_xray_profile(config)
    if errors:
        print("[Xray profiles] validation failed for " + path + ": " + "; ".join(errors))
        return False

    temp_path = path + ".tmp"
    try:
        with open(temp_path, "w", encoding="utf-8", newline="\n") as output_file:
            json.dump(config, output_file, ensure_ascii=False, indent=2)
            output_file.write("\n")
        import os
        os.replace(temp_path, path)
    except OSError as exc:
        print("[Xray profiles] cannot write " + path + ": " + type(exc).__name__)
        try:
            os.remove(temp_path)
        except OSError:
            pass
        return False

    print("[Xray profiles] " + path + ": " + str(len(new_nodes))
          + " fresh servers (cdn=" + str(len(cdn_tags))
          + ", fast=" + str(len(fast_tags)) + ")")
    return True





def refresh_bs_subscription(links):
    """Publish BS servers as a manual Happ list, without automatic connection."""
    unique = []
    seen = set()
    for link in links:
        candidate = str(link or "").strip()
        if not valid_share_link(candidate):
            continue
        key = normalize_link_key(candidate)
        if key in seen:
            continue
        seen.add(key)
        unique.append(candidate)
        if len(unique) >= MAX_BS_SUBSCRIPTION_NODES:
            break

    if len(unique) < MIN_BS_SUBSCRIPTION_NODES:
        print(
            "[BS] refusing to replace Nova vpn bs: only " + str(len(unique))
            + " unique valid nodes; minimum is " + str(MIN_BS_SUBSCRIPTION_NODES)
            + ". Keeping the previous subscription."
        )
        return False

    # The list refreshes hourly in Happ, but it never auto-connects or auto-switches.
    header = (
        "#profile-title: 🎄🎅 NOVA VPN BS ❄️🎄\n"
        "#profile-update-interval: 1\n"
        "#subscription-autoconnect: 0\n"
    )
    output = header + "\n".join(unique) + "\n"
    path = "Nova vpn bs"
    try:
        with open(path, "r", encoding="utf-8") as existing_file:
            old_output = existing_file.read()
    except OSError:
        old_output = ""

    if output == old_output:
        print("[BS] Nova vpn bs unchanged (" + str(len(unique)) + " servers)")
        return True

    temp_path = path + ".tmp"
    try:
        with open(temp_path, "w", encoding="utf-8", newline="\n") as output_file:
            output_file.write(output)
        import os
        os.replace(temp_path, path)
    except OSError as exc:
        print("[BS] cannot write Nova vpn bs: " + type(exc).__name__)
        try:
            import os
            os.remove(temp_path)
        except OSError:
            pass
        return False

    print("[BS] Nova vpn bs updated with " + str(len(unique))
          + " manual servers (maximum " + str(MAX_BS_SUBSCRIPTION_NODES) + ")")
    return True


MAX_AUTO_JSON_NODES = 750


def share_uri_to_xray(link, source_name, index):
    """Convert supported V2Ray share URIs into Xray outbound dictionaries."""
    try:
        raw = str(link or "").strip()
        if "://" not in raw:
            return None
        scheme = raw.split("://", 1)[0].lower()
        tag = "src-" + re.sub(r"[^a-z0-9]+", "-", source_name.lower()).strip("-")[:12]
        tag += "-" + str(index).zfill(4)

        if scheme == "vmess":
            payload = raw.split("://", 1)[1].split("#", 1)[0].split("?", 1)[0]
            decoded = b64decode_text(payload)
            if not decoded:
                return None
            vm = json.loads(decoded)
            display_name = str(vm.get("ps") or vm.get("name") or "").strip()
            address = vm.get("add")
            port = vm.get("port")
            user_id = vm.get("id")
            if not address or not valid_port(port) or not user_id:
                return None

            network = str(vm.get("net") or "tcp").lower()
            if network == "raw":
                network = "tcp"
            stream = build_stream_settings(
                network=network,
                security="tls" if str(vm.get("tls") or "").lower() == "tls" else "none",
                sni=vm.get("sni") or "",
                fingerprint=vm.get("fp") or "",
                alpn=vm.get("alpn") or "",
                host=vm.get("host") or "",
                path=vm.get("path") or "",
                header_type=vm.get("type") or "",
                service_name=vm.get("path") if network == "grpc" else "",
            )
            return {
                "tag": tag,
                "_nova_name": display_name,
                "protocol": "vmess",
                "settings": {
                    "vnext": [{
                        "address": str(address),
                        "port": int(port),
                        "users": [{
                            "id": str(user_id),
                            "alterId": int(vm.get("aid") or 0),
                            "security": str(vm.get("scy") or "auto"),
                        }],
                    }]
                },
                "streamSettings": stream,
            }

        # Parse the URI after the custom scheme. All fields stay source-controlled.
        parsed = urlsplit(raw)
        query = {key: values[-1] for key, values in parse_qs(parsed.query, keep_blank_values=True).items()}
        display_name = unquote(parsed.fragment or "").strip()
        if scheme == "ss":
            outbound = shadowsocks_uri_to_xray(raw, tag)
            if outbound is not None:
                outbound["_nova_name"] = display_name
            return outbound

        # Some SOCKS feeds publish Base64-encoded user:pass@endpoint records.
        if scheme == "socks":
            socks_payload = raw.split("://", 1)[1]
            socks_authority, separator, socks_fragment = socks_payload.partition("#")
            socks_authority_no_query = socks_authority.split("?", 1)[0]
            if "@" not in socks_authority_no_query:
                decoded = b64decode_text(socks_authority_no_query)
                if decoded and "@" in decoded:
                    raw = "socks://" + decoded + (("#" + socks_fragment) if separator else "")

        try:
            address = parsed.hostname
            port = parsed.port
        except ValueError:
            return None
        if not address or not valid_port(port):
            return None

        username = unquote(parsed.username or "")
        password = unquote(parsed.password or "")
        if scheme == "socks":
            socks_server = {"address": address, "port": int(port)}
            if username or password:
                if not username:
                    return None
                socks_server["users"] = [{"user": username, "pass": password}]
            return {
                "tag": tag,
                "_nova_name": display_name,
                "protocol": "socks",
                "settings": {"servers": [socks_server]},
            }

        network = str(query.get("type") or "tcp").lower()
        if network in ("raw", ""):
            network = "tcp"
        if network not in ("tcp", "ws", "grpc", "xhttp", "splithttp", "httpupgrade"):
            return None

        security = str(query.get("security") or "none").lower()
        if security not in ("none", "tls", "reality"):
            return None

        stream = build_stream_settings(
            network=network,
            security=security,
            sni=query.get("sni") or "",
            fingerprint=query.get("fp") or "",
            alpn=query.get("alpn") or "",
            host=query.get("host") or "",
            path=query.get("path") or "",
            header_type=query.get("headerType") or "",
            service_name=query.get("serviceName") or "",
            authority=query.get("authority") or "",
            mode=query.get("mode") or "",
            extra=query.get("extra") or "",
            public_key=query.get("pbk") or "",
            short_id=query.get("sid") or "",
            spider_x=query.get("spx") or "",
            allow_insecure=query.get("allowInsecure") or query.get("insecure") or "",
            obfs=query.get("obfs") or "",
            obfs_password=query.get("obfs-password") or "",
        )

        if scheme == "vless":
            if not username:
                return None
            user = {"id": username, "encryption": query.get("encryption") or "none"}
            if query.get("flow"):
                user["flow"] = query["flow"]
            return {
                "tag": tag,
                "_nova_name": display_name,
                "protocol": "vless",
                "settings": {
                    "vnext": [{
                        "address": address,
                        "port": int(port),
                        "users": [user],
                    }]
                },
                "streamSettings": stream,
            }

        if scheme == "trojan":
            credential = username or password
            if not credential:
                return None
            return {
                "tag": tag,
                "_nova_name": display_name,
                "protocol": "trojan",
                "settings": {
                    "servers": [{
                        "address": address,
                        "port": int(port),
                        "password": credential,
                    }]
                },
                "streamSettings": stream,
            }

        if scheme in ("hysteria2", "hy2"):
            credential = username or password
            if not credential:
                return None
            hs = {"version": 2, "auth": credential}
            if query.get("obfs", "").lower() == "salamander" and query.get("obfs-password"):
                hs["udpmask"] = [{
                    "type": "salamander",
                    "settings": {"password": query["obfs-password"]},
                }]
            tls = stream.get("tlsSettings") or {}
            tls.setdefault("alpn", ["h3"])
            return {
                "tag": tag,
                "_nova_name": display_name,
                "protocol": "hysteria",
                "settings": {
                    "version": 2,
                    "address": address,
                    "port": int(port),
                    "auth": credential,
                },
                "streamSettings": {
                    "network": "hysteria",
                    "security": "tls",
                    "tlsSettings": tls,
                    "hysteriaSettings": hs,
                },
            }

    except (ValueError, TypeError, KeyError, json.JSONDecodeError):
        return None
    return None


def shadowsocks_uri_to_xray(raw, tag):
    """Convert SIP002 and Base64 Shadowsocks URIs."""
    try:
        body = raw.split("://", 1)[1].split("#", 1)[0]
        body = body.split("?", 1)[0]
        method = password = address = port = None

        if "@" in body:
            userinfo, endpoint = body.rsplit("@", 1)
            decoded = b64decode_text(unquote(userinfo))
            auth = decoded if decoded else unquote(userinfo)
            if ":" not in auth:
                return None
            method, password = auth.split(":", 1)
            endpoint = urlsplit("//" + endpoint)
            address, port = endpoint.hostname, endpoint.port
        else:
            decoded = b64decode_text(body)
            if not decoded or "@" not in decoded:
                return None
            auth, endpoint_text = decoded.rsplit("@", 1)
            if ":" not in auth:
                return None
            method, password = auth.split(":", 1)
            endpoint = urlsplit("//" + endpoint_text)
            address, port = endpoint.hostname, endpoint.port

        if not method or password is None or not address or not valid_port(port):
            return None
        return {
            "tag": tag,
            "protocol": "shadowsocks",
            "settings": {
                "servers": [{
                    "address": address,
                    "port": int(port),
                    "method": method,
                    "password": password,
                }]
            },
            "streamSettings": {"network": "tcp"},
        }
    except (ValueError, TypeError):
        return None


def build_stream_settings(
    network, security, sni="", fingerprint="", alpn="", host="", path="",
    header_type="", service_name="", authority="", mode="", extra="",
    public_key="", short_id="", spider_x="", allow_insecure="",
    obfs="", obfs_password="",
):
    """Build streamSettings for common VLESS/VMess/Trojan share-link transports."""
    stream = {"network": network, "security": security}

    if security == "tls":
        tls = {}
        if sni:
            tls["serverName"] = sni
        if fingerprint:
            tls["fingerprint"] = fingerprint
        if alpn:
            tls["alpn"] = [item.strip() for item in alpn.split(",") if item.strip()]
        if allow_insecure.lower() in ("1", "true"):
            tls["allowInsecure"] = True
        stream["tlsSettings"] = tls

    elif security == "reality":
        reality = {}
        if sni:
            reality["serverName"] = sni
        if fingerprint:
            reality["fingerprint"] = fingerprint
        if public_key:
            reality["publicKey"] = public_key
        if short_id:
            reality["shortId"] = short_id
        if spider_x:
            reality["spiderX"] = spider_x
        stream["realitySettings"] = reality

    if network == "ws":
        ws = {}
        if path:
            ws["path"] = path
        if host:
            ws["headers"] = {"Host": host}
        stream["wsSettings"] = ws

    elif network == "grpc":
        grpc = {}
        if service_name:
            grpc["serviceName"] = service_name
        if authority:
            grpc["authority"] = authority
        if mode == "multi":
            grpc["multiMode"] = True
        stream["grpcSettings"] = grpc

    elif network in ("xhttp", "splithttp"):
        xhttp = {}
        if path:
            xhttp["path"] = path
        if host:
            xhttp["host"] = host
        if mode:
            xhttp["mode"] = mode
        if extra:
            try:
                xhttp["extra"] = json.loads(extra)
            except json.JSONDecodeError:
                pass
        key = "xhttpSettings" if network == "xhttp" else "splithttpSettings"
        stream[key] = xhttp

    elif network == "httpupgrade":
        upgrade = {}
        if path:
            upgrade["path"] = path
        if host:
            upgrade["host"] = host
        stream["httpupgradeSettings"] = upgrade

    elif network == "tcp" and header_type and header_type != "none":
        stream["tcpSettings"] = {"header": {"type": header_type}}

    return stream


def refresh_nova_json_profiles(korol_text, source_nodes=None, source_issues=None):
    """Build Nova JSON profiles only when all selected upstreams look healthy."""
    profiles_sources_healthy = not bool(source_issues)
    if source_issues:
        print(
            "[Xray profiles] AUTO and BS AUTO will be kept because source health is uncertain: "
            + ", ".join(sorted(set(source_issues)))
            + ". The standalone manual BS subscription will still be refreshed."
        )

    pool = []
    seen = set()
    source_nodes = source_nodes or {}

    # First priority: upstream lists explicitly published as alive_plain.
    # Then other current subscriptions; every run fetches their latest URL contents.
    # VLESSFORU is intentionally excluded from AUTO and BS AUTO.
    source_order = [
        "FastNodes Verified",
        "Morpheus Verified",
        "Free-Nodes Public",
        "NodesRadar V2Ray",
        "Firefox Public Feed",
        "Pizduk sub", "Pozor", "Free Nodes",
    ]
    bs_pool = []
    bs_seen = set()
    bs_links_by_identity = {}
    bs_source_pools = {}
    for source_name in source_order:
        links = source_nodes.get(source_name, [])
        converted = 0
        source_bs_pool = []
        for index, link in enumerate(links, start=1):
            outbound = share_uri_to_xray(link, source_name, index)
            if outbound is None or not is_cross_platform_xray_node(outbound):
                continue
            identity = xray_node_identity(outbound)
            if identity is None or identity in seen:
                continue
            outbound["_nova_latency_ms"] = LIVE_LATENCY_BY_KEY.get(normalize_link_key(link), 1e9)
            seen.add(identity)
            pool.append(outbound)
            # BS AUTO now shares the complete compatible source pool.
            # This increases regional diversity while preserving de-duplication
            # and the same platform-compatibility filter as the main AUTO profile.
            if identity not in bs_seen:
                bs_seen.add(identity)
                bs_pool.append(copy.deepcopy(outbound))
                source_bs_pool.append(copy.deepcopy(outbound))
                bs_links_by_identity[identity] = link
            converted += 1
        bs_source_pools[source_name] = source_bs_pool
        print("[Xray profiles] " + source_name + ": converted " + str(converted)
              + "/" + str(len(links)) + " share links")

    # All nodes now come exclusively from the selected subscription feeds.
    json_pool = []
    json_added = 0
    for outbound in json_pool:
        identity = xray_node_identity(outbound)
        if identity is None or identity in seen:
            continue
        seen.add(identity)
        pool.append(copy.deepcopy(outbound))
        json_added += 1
    print("[Xray profiles] Xray JSON additional nodes: " + str(json_added))
    print("[Xray profiles] combined unique pool: " + str(len(pool)))

    if len(pool) < 10:
        print("[Xray profiles] automatic profiles skipped: insufficient fresh pool")
        auto_nodes = []
        bs_nodes = []
    else:
        # AUTO and BS AUTO keep their original source pool.
        # The additional whitelist feeds below are reserved for manual Nova vpn bs.
        auto_nodes = select_xray_nodes(pool, {
            "cdn": 50, "reality": 50, "hysteria": 10, "other": 10
        })
        bs_nodes = select_xray_nodes(bs_pool, {
            "cdn": 25, "reality": 20, "hysteria": 0, "other": 15
        })

    manual_bs_pool = [copy.deepcopy(node) for node in bs_pool]
    manual_bs_seen = {
        identity for node in manual_bs_pool
        for identity in [xray_node_identity(node)] if identity
    }
    manual_bs_links_by_identity = dict(bs_links_by_identity)

    for source_name in BS_EXTRA_SOURCE_NAMES:
        links = source_nodes.get(source_name, [])
        converted = 0
        duplicates = 0
        source_bs_pool = []
        for index, link in enumerate(links, start=1):
            outbound = share_uri_to_xray(link, source_name, index)
            if outbound is None or not is_cross_platform_xray_node(outbound):
                continue
            identity = xray_node_identity(outbound)
            if identity is None:
                continue
            if identity in manual_bs_seen:
                duplicates += 1
                continue
            outbound["_nova_latency_ms"] = LIVE_LATENCY_BY_KEY.get(
                normalize_link_key(link), 1e9
            )
            manual_bs_seen.add(identity)
            manual_bs_pool.append(outbound)
            source_bs_pool.append(copy.deepcopy(outbound))
            manual_bs_links_by_identity[identity] = link
            converted += 1
        bs_source_pools[source_name] = source_bs_pool
        print(
            "[BS] " + source_name + ": added " + str(converted)
            + "/" + str(len(links)) + " compatible links; duplicates="
            + str(duplicates)
        )

    # Include the complete verified VLESSFORU pool first in manual BS.
    # It is deliberately absent from source_order, so AUTO and BS AUTO never
    # receive VLESSFORU entries. Other BS feeds retain their balanced quotas.
    manual_bs_nodes = []
    selected_bs_identities = set()
    for outbound in bs_source_pools.get("VLESSFORU", []):
        identity = xray_node_identity(outbound)
        if identity is None or identity in selected_bs_identities:
            continue
        selected_bs_identities.add(identity)
        manual_bs_nodes.append((categorize_xray_node(outbound), copy.deepcopy(outbound)))

    other_bs_sources = [
        name for name in source_order + list(BS_EXTRA_SOURCE_NAMES)
        if name != "VLESSFORU"
    ]
    for source_name in other_bs_sources:
        source_selected = select_xray_nodes(
            bs_source_pools.get(source_name, []),
            {"cdn": 4, "reality": 5, "hysteria": 0, "other": 3},
        )
        for category, outbound in source_selected:
            identity = xray_node_identity(outbound)
            if identity is None or identity in selected_bs_identities:
                continue
            selected_bs_identities.add(identity)
            manual_bs_nodes.append((category, outbound))

    # If a source-stratified sample is slightly below the minimum, fill only
    # from the remaining servers that passed the full Xray HTTPS data-plane test.
    if len(manual_bs_nodes) < MIN_BS_SUBSCRIPTION_NODES:
        remaining = []
        for outbound in manual_bs_pool:
            identity = xray_node_identity(outbound)
            if identity and identity not in selected_bs_identities:
                remaining.append(outbound)
        remaining.sort(
            key=lambda node: float(node.get("_nova_latency_ms", 1e9))
        )
        for outbound in remaining:
            identity = xray_node_identity(outbound)
            if identity is None or identity in selected_bs_identities:
                continue
            selected_bs_identities.add(identity)
            manual_bs_nodes.append((
                categorize_xray_node(outbound),
                copy.deepcopy(outbound),
            ))
            if len(manual_bs_nodes) >= MIN_BS_SUBSCRIPTION_NODES:
                break
        print("[BS] verified-pool fallback completed; selected="
              + str(len(manual_bs_nodes)) + "/" + str(MIN_BS_SUBSCRIPTION_NODES))

    print("[BS] manual source pools=" + str(len(bs_source_pools))
          + ", combined unique pool=" + str(len(manual_bs_pool))
          + ", selected=" + str(len(manual_bs_nodes))
          + " (up to 12 per source)")

    # Refresh each AUTO profile independently from the currently verified pool.
    # A shortage in one profile must not leave the other profile stale.
    if profiles_sources_healthy and len(auto_nodes) >= 60:
        refresh_json_profile(
            "🎄NOVA VPN AUTO🎄",
            "🎄 NOVA VPN AUTO ❄️",
            "p-",
            auto_nodes,
            "auto",
        )
    else:
        print(
            "[Xray profiles] keeping previous AUTO file "
            + "(healthy_sources=" + str(profiles_sources_healthy)
            + ", verified_AUTO=" + str(len(auto_nodes)) + "/60)."
        )

    if profiles_sources_healthy and len(bs_nodes) >= 40:
        refresh_json_profile(
            "🎄NOVA VPN BS AUTO🎄",
            "🎄 NOVA VPN BS AUTO ❄️",
            "S",
            bs_nodes,
            "bs",
        )
    else:
        print(
            "[Xray profiles] keeping previous BS AUTO file "
            + "(healthy_sources=" + str(profiles_sources_healthy)
            + ", verified_BS_AUTO=" + str(len(bs_nodes)) + "/40)."
        )

    # Manual BS has its own source pool and must not depend on the AUTO profile gate.
    if len(manual_bs_nodes) < MIN_BS_SUBSCRIPTION_NODES:
        print(
            "[BS] refusing to replace Nova vpn bs: only "
            + str(len(manual_bs_nodes)) + " selected nodes; minimum is "
            + str(MIN_BS_SUBSCRIPTION_NODES) + ". Keeping the previous subscription."
        )
        return

    bs_links = []
    for _category, outbound in manual_bs_nodes:
        identity = xray_node_identity(outbound)
        link = manual_bs_links_by_identity.get(identity)
        if link:
            bs_links.append(link)
    refresh_bs_subscription(bs_links)

async def probe_xray_endpoint(outbound, semaphore):
    """Check whether a parsed proxy endpoint is reachable from the runner.

    TCP-based protocols receive a TCP check; TLS endpoints also get a TLS
    handshake. Hysteria/QUIC is retained as unverified because a TCP probe
    cannot safely determine whether its UDP service is alive.
    """
    protocol = str(outbound.get("protocol") or "").lower()
    settings = outbound.get("settings") or {}
    stream = outbound.get("streamSettings") or {}

    if protocol in ("hysteria", "hysteria2"):
        return None

    if protocol in ("vless", "vmess"):
        servers = settings.get("vnext") or []
        if not servers:
            return False
        server = servers[0]
    else:
        servers = settings.get("servers") or []
        if not servers:
            return False
        server = servers[0]

    host = str(server.get("address") or "").strip()
    port = server.get("port")
    if not host or not valid_port(port):
        return False

    security = str(stream.get("security") or "none").lower()
    tls = stream.get("tlsSettings") or {}
    sni = str(tls.get("serverName") or host)

    async with semaphore:
        try:
            started = asyncio.get_running_loop().time()
            if security == "tls":
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                context.check_hostname = False
                context.verify_mode = ssl.CERT_NONE
                try:
                    _reader, writer = await asyncio.wait_for(
                        asyncio.open_connection(
                            host,
                            int(port),
                            ssl=context,
                            server_hostname=sni,
                        ),
                        timeout=LIVE_CHECK_TIMEOUT,
                    )
                except ssl.SSLError:
                    # If the source requires a custom uTLS fingerprint, this
                    # generic Python TLS client cannot verify it. Keep it as
                    # unverified and rank it after successful TLS handshakes.
                    if tls.get("fingerprint"):
                        return None
                    raise
            else:
                _reader, writer = await asyncio.wait_for(
                    asyncio.open_connection(host, int(port)),
                    timeout=LIVE_CHECK_TIMEOUT,
                )

            latency_ms = (asyncio.get_running_loop().time() - started) * 1000.0
            writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), timeout=1.0)
            except (OSError, asyncio.TimeoutError):
                pass
            return round(latency_ms, 2)
        except (OSError, asyncio.TimeoutError, ValueError, ssl.SSLError):
            return False


async def filter_live_source_nodes(source_nodes):
    """Keep reachable TCP proxy endpoints before publishing AUTO/Happ files."""
    global LIVE_LATENCY_BY_KEY
    LIVE_LATENCY_BY_KEY = {}
    filtered = {name: [] for name in source_nodes}
    pending_by_source = {name: [] for name in source_nodes}
    unchecked = 0
    udp_unverified = 0

    for source_name, links in source_nodes.items():
        for index, link in enumerate(links, start=1):
            outbound = share_uri_to_xray(link, source_name, index)
            if outbound is None:
                # Unsupported schemes remain out of the verified publication pool.
                unchecked += 1
                continue

            protocol = str(outbound.get("protocol") or "").lower()
            if protocol in ("hysteria", "hysteria2"):
                # QUIC cannot be established with a TCP-only check. The later
                # Xray data-plane test must pass before these links are published.
                pending_by_source[source_name].append((source_name, link, outbound))
                udp_unverified += 1
                continue

            pending_by_source[source_name].append((source_name, link, outbound))

    # Allocate the TCP/TLS check budget round-robin across feeds.
    checks = []
    source_indexes = Counter()
    source_order = list(pending_by_source)
    while len(checks) < MAX_LIVENESS_CHECKS:
        added = False
        for source_name in source_order:
            items = pending_by_source[source_name]
            item_index = source_indexes[source_name]
            if item_index >= len(items):
                continue
            checks.append(items[item_index])
            source_indexes[source_name] += 1
            added = True
            if len(checks) >= MAX_LIVENESS_CHECKS:
                break
        if not added:
            break

    # Candidates beyond the TCP/TLS budget are not treated as failed. They may
    # still receive the stricter Xray data-plane check in the next stage.
    for source_name in source_order:
        for _name, link, _outbound in pending_by_source[source_name][source_indexes[source_name]:]:
            filtered[source_name].append(link)
            unchecked += 1

    semaphore = asyncio.Semaphore(LIVE_CHECK_CONCURRENCY)
    statuses = await asyncio.gather(
        *(probe_xray_endpoint(outbound, semaphore) for _name, _link, outbound in checks)
    )

    reachable = 0
    unreachable = 0
    tls_unverified = 0
    for (source_name, link, _outbound), latency_ms in zip(checks, statuses):
        if latency_ms is False:
            unreachable += 1
        elif latency_ms is None:
            filtered[source_name].append(link)
            tls_unverified += 1
        else:
            filtered[source_name].append(link)
            LIVE_LATENCY_BY_KEY[normalize_link_key(link)] = float(latency_ms)
            reachable += 1

    # Stable sort: fastest measured TCP/TLS endpoints first. Keep the externally
    # ranked FastNodes order because that source already publishes test evidence.
    for source_name, links in filtered.items():
        if source_name == "FastNodes Verified":
            continue
        links.sort(key=lambda link: LIVE_LATENCY_BY_KEY.get(normalize_link_key(link), 1e9))

    total_input = sum(len(links) for links in source_nodes.values())
    total_output = sum(len(links) for links in filtered.values())
    print(
        "[AUTO-PARSER] input=" + str(total_input)
        + ", reachable_tcp=" + str(reachable)
        + ", fastest_ms=" + (str(min(LIVE_LATENCY_BY_KEY.values())) if LIVE_LATENCY_BY_KEY else "n/a")
        + ", unreachable=" + str(unreachable)
        + ", tls_unverified=" + str(tls_unverified)
        + ", udp_unverified=" + str(udp_unverified)
        + ", unchecked=" + str(unchecked)
        + ", kept=" + str(total_output)
    )
    return filtered



async def probe_xray_data_plane(outbound, semaphore):
    """Verify a real HTTPS request through one Xray outbound, not just its open TCP port."""
    xray_bin = os.environ.get("XRAY_BIN", "").strip()
    if not xray_bin or not os.path.isfile(xray_bin):
        raise RuntimeError("XRAY_BIN must point to the Xray executable for live proxy checks")

    async with semaphore:
        port_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            port_socket.bind(("127.0.0.1", 0))
            local_port = port_socket.getsockname()[1]
        finally:
            port_socket.close()

        probe_outbound = copy.deepcopy(outbound)
        probe_outbound.pop("_nova_latency_ms", None)
        probe_outbound.pop("_nova_name", None)
        probe_outbound["tag"] = "probe-out"

        config = {
            "log": {"loglevel": "none"},
            "inbounds": [{
                "tag": "probe-in",
                "listen": "127.0.0.1",
                "port": local_port,
                "protocol": "socks",
                "settings": {"auth": "noauth", "udp": False},
            }],
            "outbounds": [probe_outbound],
            "routing": {
                "rules": [{
                    "type": "field",
                    "inboundTag": ["probe-in"],
                    "outboundTag": "probe-out",
                }]
            },
        }

        process = None
        try:
            with tempfile.TemporaryDirectory(prefix="nova-xray-probe-") as temp_dir:
                config_path = os.path.join(temp_dir, "probe.json")
                with open(config_path, "w", encoding="utf-8") as config_file:
                    json.dump(config, config_file, ensure_ascii=False)

                process = await asyncio.create_subprocess_exec(
                    xray_bin,
                    "run",
                    "-c",
                    config_path,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )

                listener_ready = False
                for _attempt in range(25):
                    if process.returncode is not None:
                        return False
                    try:
                        _reader, writer = await asyncio.wait_for(
                            asyncio.open_connection("127.0.0.1", local_port),
                            timeout=0.25,
                        )
                        writer.close()
                        try:
                            await asyncio.wait_for(writer.wait_closed(), timeout=0.2)
                        except (OSError, asyncio.TimeoutError):
                            pass
                        listener_ready = True
                        break
                    except (OSError, asyncio.TimeoutError):
                        await asyncio.sleep(0.1)

                if not listener_ready:
                    return False

                connector = ProxyConnector.from_url(
                    "socks5://127.0.0.1:" + str(local_port),
                    rdns=True,
                )
                timeout = aiohttp.ClientTimeout(
                    total=3.5,
                    connect=2.5,
                    sock_connect=2.5,
                    sock_read=3.0,
                )
                started = asyncio.get_running_loop().time()
                try:
                    async with aiohttp.ClientSession(
                        connector=connector,
                        timeout=timeout,
                    ) as session:
                        # Two independent 204 endpoints reduce false negatives
                        # caused by a single probe site being unreachable.
                        for probe_url in (
                            "https://cp.cloudflare.com/generate_204",
                            "https://www.gstatic.com/generate_204",
                        ):
                            try:
                                async with session.get(
                                    probe_url,
                                    allow_redirects=False,
                                    headers={"Cache-Control": "no-cache"},
                                ) as response:
                                    await response.read()
                                    if response.status in (200, 204):
                                        elapsed = (
                                            asyncio.get_running_loop().time() - started
                                        ) * 1000.0
                                        return round(elapsed, 2)
                            except (
                                aiohttp.ClientError,
                                asyncio.TimeoutError,
                                OSError,
                                ValueError,
                            ):
                                continue
                finally:
                    await connector.close()

                return False
        except (
            OSError,
            asyncio.TimeoutError,
            ValueError,
            aiohttp.ClientError,
        ):
            return False
        finally:
            if process is not None and process.returncode is None:
                try:
                    process.terminate()
                    await asyncio.wait_for(process.wait(), timeout=1.0)
                except (ProcessLookupError, asyncio.TimeoutError):
                    try:
                        process.kill()
                    except ProcessLookupError:
                        pass
                    try:
                        await process.wait()
                    except (ProcessLookupError, asyncio.TimeoutError):
                        pass


async def filter_xray_data_plane_nodes(source_nodes):
    """Use upstream full-Xray evidence for FastNodes Verified and verify other feeds locally."""
    global LIVE_LATENCY_BY_KEY, LIVE_PROXY_LATENCY_BY_KEY

    xray_bin = os.environ.get("XRAY_BIN", "").strip()
    if not xray_bin or not os.path.isfile(xray_bin):
        raise RuntimeError(
            "XRAY_BIN is required: refusing to publish nodes without proxy verification"
        )

    LIVE_PROXY_LATENCY_BY_KEY = {}
    candidates = []
    source_test_counts = Counter()
    candidates_by_identity = {}

    for source_name, links in source_nodes.items():
        # FastNodes Verified is published only after the upstream collector's
        # current-run full-Xray HTTPS round-trip. Keep its ranking intact and
        # independently require a successful TCP/TLS check in this workflow.
        if source_name == "FastNodes Verified":
            continue

        limit = DEEP_CHECK_LIMITS.get(source_name, 0)
        if limit <= 0:
            continue

        for index, link in enumerate(links, start=1):
            if source_test_counts[source_name] >= limit:
                break

            outbound = share_uri_to_xray(link, source_name, index)
            if outbound is None:
                continue

            identity = xray_node_identity(outbound)
            if identity is None or identity in candidates_by_identity:
                continue

            candidates_by_identity[identity] = (source_name, link, outbound)
            candidates.append((source_name, link, outbound, identity))
            source_test_counts[source_name] += 1

    total = len(candidates)
    print("[XRAY-PROBE] starting local full proxy checks: " + str(total)
          + " unique candidates; concurrency=" + str(DEEP_CHECK_CONCURRENCY))

    semaphore = asyncio.Semaphore(DEEP_CHECK_CONCURRENCY)

    async def safe_probe(outbound):
        try:
            return await asyncio.wait_for(
                probe_xray_data_plane(outbound, semaphore),
                timeout=DEEP_CHECK_TIMEOUT,
            )
        except (asyncio.TimeoutError, OSError, RuntimeError, ValueError):
            return False

    results = await asyncio.gather(
        *(safe_probe(outbound) for _source, _link, outbound, _identity in candidates)
    )

    filtered = {name: [] for name in source_nodes}
    source_alive = Counter()
    source_failed = Counter()

    # FastNodes Verified has current-run full-Xray evidence from its publisher.
    # This workflow adds its own TCP/TLS reachability test and preserves its
    # already-ranked order; it does not mislabel TCP latency as proxy latency.
    for index, link in enumerate(source_nodes.get("FastNodes Verified", []), start=1):
        key = normalize_link_key(link)
        tcp_latency = LIVE_LATENCY_BY_KEY.get(key)
        outbound = share_uri_to_xray(link, "FastNodes Verified", index)
        if (
            outbound is not None
            and tcp_latency is not None
            and tcp_latency <= MAX_PROXY_LATENCY_MS
        ):
            filtered["FastNodes Verified"].append(link)
            source_alive["FastNodes Verified"] += 1

    print("[XRAY-PROBE] FastNodes Verified: upstream_full_xray_verified="
          + str(len(filtered["FastNodes Verified"]))
          + ", additionally_tcp_tls_reachable=" + str(len(filtered["FastNodes Verified"])))

    # Other sources are kept only when this runner completes a real HTTPS
    # request through the configured Xray outbound within the latency ceiling.
    for (source_name, link, _outbound, _identity), latency_ms in zip(candidates, results):
        if latency_ms is False or latency_ms > MAX_PROXY_LATENCY_MS:
            source_failed[source_name] += 1
            continue

        key = normalize_link_key(link)
        LIVE_PROXY_LATENCY_BY_KEY[key] = float(latency_ms)
        filtered[source_name].append(link)
        source_alive[source_name] += 1

    for source_name in source_nodes:
        if source_name == "FastNodes Verified":
            continue
        print(
            "[XRAY-PROBE] " + source_name
            + ": tested=" + str(source_test_counts[source_name])
            + ", working=" + str(source_alive[source_name])
            + ", failed=" + str(source_failed[source_name])
            + ", kept=" + str(len(filtered[source_name]))
        )

    print("[XRAY-PROBE] locally_verified="
          + str(len(LIVE_PROXY_LATENCY_BY_KEY))
          + "/" + str(total) + " candidates")
    return filtered

def refresh_real_subscription(source_nodes):
    """Refresh the legacy Real nova vpn Happ file from data-plane-verified nodes."""
    source_order = list(dict.fromkeys(
        list(HAPP_SOURCE_NAMES) + list(BS_EXTRA_SOURCE_NAMES)
    ))

    source_lists = [
        list(source_nodes.get(source_name, []))
        for source_name in source_order
    ]

    unique = []
    seen = set()
    longest_source = max((len(items) for items in source_lists), default=0)
    for index in range(longest_source):
        for source_index, items in enumerate(source_lists):
            if index >= len(items):
                continue
            link = items[index].strip()
            outbound = share_uri_to_xray(
                link, source_order[source_index], index + 1
            )
            identity = xray_node_identity(outbound) if outbound else None
            if not valid_share_link(link) or identity is None or identity in seen:
                continue
            seen.add(identity)
            unique.append(link)
            if len(unique) >= 120:
                break
        if len(unique) >= 120:
            break

    if len(unique) < MIN_NODES_TO_PUBLISH:
        print("[REAL] keeping previous Real nova vpn: only "
              + str(len(unique)) + " verified nodes")
        return False

    output = (
        "#profile-title: 🎄 Nova VPN ❄️\n"
        "#profile-update-interval: 60\n"
        + "\n".join(unique)
        + "\n"
    )

    path = "Real nova vpn"
    try:
        with open(path, "r", encoding="utf-8") as current_file:
            current = current_file.read()
    except OSError:
        current = ""

    if current == output:
        print("[REAL] Real nova vpn unchanged (" + str(len(unique)) + " nodes)")
        return True

    temp_path = path + ".tmp"
    try:
        with open(temp_path, "w", encoding="utf-8", newline="\n") as output_file:
            output_file.write(output)
        os.replace(temp_path, path)
    except OSError as exc:
        print("[REAL] cannot write Real nova vpn: " + type(exc).__name__)
        try:
            os.remove(temp_path)
        except OSError:
            pass
        return False

    print("[REAL] Real nova vpn refreshed with "
          + str(len(unique)) + " verified nodes")
    return True


async def main():
    connector = aiohttp.TCPConnector(limit=12, ttl_dns_cache=300)
    semaphore = asyncio.Semaphore(8)

    async with aiohttp.ClientSession(
        timeout=REQUEST_TIMEOUT,
        connector=connector,
        trust_env=True,
    ) as session:
        results = await asyncio.gather(
            *(fetch_source(session, semaphore, name, url) for name, url in SOURCES)
        )

    collected = []
    source_counts = {}
    source_nodes = {}
    failed_sources = []

    # Store feeds separately; this lets the output use a balanced small sample.
    for name, body, error in results:
        if error or body is None:
            failed_sources.append((name, error or "empty response"))
            source_counts[name] = 0
            source_nodes[name] = []
            print("[SOURCE] " + name + ": failed (" + (error or "empty response") + ")")
            continue

        candidates = parse_payload(body)
        print("[PARSE] " + name + ": candidates=" + str(len(candidates)) + ", bytes=" + str(len(body.encode("utf-8"))))
        valid = []
        for candidate in candidates:
            candidate = candidate.strip()
            if valid_share_link(candidate):
                valid.append(candidate)

        source_counts[name] = len(valid)
        source_nodes[name] = valid
        collected.extend((name, link) for link in valid)
        print("[SOURCE] " + name + ": received " + str(len(valid)) + " valid links")

    # Every downstream profile uses the same current-run verified source pool.
    source_nodes = await filter_live_source_nodes(source_nodes)
    source_nodes = await filter_xray_data_plane_nodes(source_nodes)
    refresh_real_subscription(source_nodes)

    # Do not publish a partial AUTO/BS profile when a required feed is missing,
    # malformed, empty, or has no endpoints that passed the liveness checks.
    profile_source_issues = [
        name for name, _error in failed_sources
        if name in HAPP_REQUIRED_SOURCE_NAMES
    ]
    for name in HAPP_REQUIRED_SOURCE_NAMES:
        if not source_counts.get(name, 0):
            profile_source_issues.append(name + " (no valid links)")
        elif not source_nodes.get(name):
            profile_source_issues.append(name + " (no reachable endpoints)")

    # Happ is assembled only from links that passed this run's checks.
    # FastNodes Verified carries upstream full-Xray evidence and is also checked
    # for TCP/TLS reachability here; all other feeds receive a local Xray HTTPS test.
    happ_source_lists = [
        (source_name, list(source_nodes.get(source_name, [])))
        for source_name in HAPP_SOURCE_NAMES
    ]
    missing_happ_sources = [
        source_name for source_name, items in happ_source_lists if not items
    ]

    unique = []
    seen = set()
    duplicate_count = 0
    rejected_count = 0
    max_source_length = max(
        (len(items) for _source_name, items in happ_source_lists), default=0
    )

    # Round-robin across providers so one huge feed cannot fill the subscription
    # before smaller independent sources contribute any verified nodes.
    for index in range(max_source_length):
        for source_name, items in happ_source_lists:
            if index >= len(items):
                continue
            link = items[index].strip()
            key = normalize_link_key(link)
            if key in seen:
                duplicate_count += 1
                continue
            if not valid_share_link(link):
                rejected_count += 1
                continue
            seen.add(key)
            unique.append(link)
            if len(unique) >= MAX_HAPP_NODES:
                break
        if len(unique) >= MAX_HAPP_NODES:
            break

    verified_candidates = sum(len(items) for _name, items in happ_source_lists)
    print("[HAPP] selected_sources=" + str(len(HAPP_SOURCE_NAMES))
          + ", verified_candidates=" + str(verified_candidates)
          + ", unique_links=" + str(len(unique))
          + ", duplicates=" + str(duplicate_count)
          + ", malformed_links=" + str(rejected_count)
          + ", cap=" + str(MAX_HAPP_NODES))
    if missing_happ_sources:
        print("[HAPP] feeds with no links this run: "
              + ", ".join(missing_happ_sources))

    # Never replace the last known-good subscription with an undersized test result.
    if len(unique) < MIN_NODES_TO_PUBLISH:
        print("[WRITE] keeping previous happ.txt: only "
              + str(len(unique)) + " verified links; minimum is "
              + str(MIN_NODES_TO_PUBLISH))
    else:
        output = HEADER + "\n".join(unique) + "\n"
        with open("happ.txt", "r", encoding="utf-8") as existing_file:
            old_output = existing_file.read()
        if output == old_output:
            print("[WRITE] happ.txt unchanged")
        else:
            with open("happ.txt", "w", encoding="utf-8", newline="\n") as output_file:
                output_file.write(output)
            print("[WRITE] happ.txt replaced with "
                  + str(len(unique)) + " currently verified links from "
                  + str(len(HAPP_SOURCE_NAMES)) + " public feeds")

    print("[JSON-SUMMARY] " + json.dumps(JSON_STATS, ensure_ascii=False, sort_keys=True))
    print("[SUMMARY] sources=" + str(len(SOURCES))
          + ", failed_sources=" + str(len(failed_sources))
          + ", happ_sources=" + str(len(HAPP_SOURCE_NAMES))
          + ", cap=" + str(MAX_NODES))

    # Refresh both Nova Xray JSON profiles from the selected feeds on every run.
    refresh_nova_json_profiles(None, source_nodes, profile_source_issues)


if __name__ == "__main__":
    asyncio.run(main())
