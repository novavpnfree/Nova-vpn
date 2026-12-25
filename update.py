#!/usr/bin/env python3
# Build a Happ-compatible subscription from public text/Base64/Xray JSON sources.
# Uses only Python stdlib + aiohttp.

import asyncio
import base64
import binascii
import json
import re
from collections import Counter
from urllib.parse import (
    quote,
    quote_plus,
    urlencode,
    urlsplit,
    urldefrag,
)

import aiohttp


SOURCES = [
    # Sources supplied for the current update: already-filtered plain lists first.
    ("Apex BS", "https://raw.githubusercontent.com/Diversan313/apex-parser/main/subs/main/alive_plain_bs.txt"),
    ("Apex BL", "https://raw.githubusercontent.com/Diversan313/apex-parser/main/subs/main/alive_plain_bl.txt"),

    # Existing sources.
    ("Pizduk sub", "https://raw.githubusercontent.com/PizdukMod/PizdukVPN/refs/heads/main/sub"),
    ("Pizduk wl", "https://raw.githubusercontent.com/PizdukMod/PizdukVPN/refs/heads/main/wl"),
    ("VLESSFORU", "https://sub.vlessfo.ru/vlessforu/working_configs.txt"),
    ("Matin super-sub", "https://raw.githubusercontent.com/MatinGhanbari/v2ray-configs/main/subscriptions/v2ray/super-sub.txt"),

    # Xray JSON is parsed and converted into share links (not copied as raw JSON).
    ("Korol Xray JSON", "https://raw.githubusercontent.com/Korol5028/sub-aggregator/main/output/xray.json"),
]

SCHEMES = ("vless://", "vmess://", "trojan://", "hysteria2://", "hy2://", "ss://", "socks://")
MAX_SOURCE_BYTES = 12 * 1024 * 1024
# Keep the published Happ list small to reduce ping checks and UI stalls.
MAX_NODES = 90
MIN_NODES_TO_PUBLISH = 20
SOURCE_LIMITS = {
    "Apex BS": 30,
    "Apex BL": 30,
    "Korol Xray JSON": 15,
    "VLESSFORU": 8,
    "Pizduk sub": 3,
    "Pizduk wl": 2,
    "Matin super-sub": 2,
}
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=50, connect=12, sock_read=40)
USER_AGENT = "NOVA-Happ-Subscription-Builder/2.2"
JSON_STATS = Counter()


HEADER = """#profile-title: 🎄 NOVA VPN AUTO ❄️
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
    if scheme == "ss" and "@" not in authority:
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
    headers = {"User-Agent": USER_AGENT, "Accept": "text/plain,application/json,*/*"}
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

    unique = []
    seen = set()
    duplicate_count = 0
    rejected_count = 0
    selected_per_source = Counter()

    def add_candidate(source_name, link):
        nonlocal duplicate_count, rejected_count
        key = normalize_link_key(link)
        if key in seen:
            duplicate_count += 1
            return False
        if not valid_share_link(link):
            rejected_count += 1
            return False
        seen.add(key)
        unique.append(link)
        selected_per_source[source_name] += 1
        return True

    # Fixed quotas stop the huge JSON feed from flooding Happ with hundreds of entries.
    # Recently refreshed alive_plain feeds have the highest priority.
    for source_name, _url in SOURCES:
        quota = SOURCE_LIMITS.get(source_name, 0)
        for link in source_nodes.get(source_name, []):
            if selected_per_source[source_name] >= quota or len(unique) >= MAX_NODES:
                break
            add_candidate(source_name, link)
        print("[SELECT] " + source_name + ": " + str(selected_per_source[source_name]) + "/" + str(quota))

    # Fill missing quota slots from other current feeds, still respecting MAX_NODES.
    if len(unique) < MAX_NODES:
        for source_name, _url in SOURCES:
            for link in source_nodes.get(source_name, []):
                if len(unique) >= MAX_NODES:
                    break
                add_candidate(source_name, link)
            if len(unique) >= MAX_NODES:
                break

    print("[LIMIT] selected " + str(len(unique)) + "/" + str(MAX_NODES) + " nodes")
    print("[JSON-SUMMARY] " + json.dumps(JSON_STATS, ensure_ascii=False, sort_keys=True))
    print("[SUMMARY] sources=" + str(len(SOURCES))
          + ", raw_valid=" + str(len(collected))
          + ", unique=" + str(len(unique))
          + ", duplicates=" + str(duplicate_count)
          + ", rejected=" + str(rejected_count)
          + ", failed_sources=" + str(len(failed_sources)))

    # Never replace a previously good subscription with an empty/broken result.
    if len(unique) < MIN_NODES_TO_PUBLISH:
        raise SystemExit(
            "Refusing to overwrite happ.txt: only "
            + str(len(unique)) + " valid unique nodes; minimum is "
            + str(MIN_NODES_TO_PUBLISH)
        )

    output = HEADER + "\n".join(unique) + "\n"
    with open("happ.txt", "r", encoding="utf-8") as existing_file:
        old_output = existing_file.read()
    if output == old_output:
        print("[WRITE] happ.txt unchanged")
        return

    with open("happ.txt", "w", encoding="utf-8", newline="\n") as output_file:
        output_file.write(output)

    print("[WRITE] happ.txt updated with " + str(len(unique)) + " unique Happ links")


if __name__ == "__main__":
    asyncio.run(main())
