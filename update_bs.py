#!/usr/bin/env python3
"""Build only NOVA VPN BS from the four selected feeds and verify real proxy traffic."""

import asyncio
import copy
import json
import os
import socket
import tempfile

import aiohttp
import update as builder


BS_SOURCES = [
    ("VLESSFORU", "https://sub.vlessfo.ru/vlessforu/working_configs.txt"),
    ("Pozor", "https://pozor.bond/sub/h4hzbsee53be"),
    ("Pizduk whitelist", "https://raw.githubusercontent.com/PizdukMod/PizdukVPN/refs/heads/main/wl"),
    ("Bunker Premium", "https://hub.mos.ru/akelladejavu/bunker-premium/-/raw/main/pass_b64.txt"),
]

# Check a broad slice from every feed. The final output remains capped at 300.
BS_CHECK_LIMITS = {
    "VLESSFORU": 300,
    "Pozor": 300,
    "Pizduk whitelist": 300,
    "Bunker Premium": 300,
}

# Probe several independent HTTPS destinations so one blocked test host does
# not cause a working proxy to be discarded.
BS_PROBE_URLS = (
    "https://cp.cloudflare.com/generate_204",
    "https://www.gstatic.com/generate_204",
    "https://www.google.com/generate_204",
    "https://www.msftconnecttest.com/connecttest.txt",
    "https://example.com/",
    "https://www.apple.com/library/test/success.html",
)


async def probe_bs_data_plane(outbound, semaphore):
    """Run a real HTTPS request through an Xray outbound with fallback targets."""
    xray_bin = os.environ.get("XRAY_BIN", "").strip()
    if not xray_bin or not os.path.isfile(xray_bin):
        raise RuntimeError("XRAY_BIN must point to the Xray executable for BS checks")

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
            with tempfile.TemporaryDirectory(prefix="nova-bs-xray-probe-") as temp_dir:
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

                connector = builder.ProxyConnector.from_url(
                    "socks5://127.0.0.1:" + str(local_port),
                    rdns=True,
                )
                timeout = aiohttp.ClientTimeout(
                    total=6.0,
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
                        for probe_url in BS_PROBE_URLS:
                            try:
                                async with session.get(
                                    probe_url,
                                    allow_redirects=False,
                                    headers={
                                        "Cache-Control": "no-cache",
                                        "User-Agent": "NOVA-BS-Connectivity-Check/1.0",
                                    },
                                ) as response:
                                    await response.content.read(2048)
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


async def main():
    # Keep BS independent from the standard and AUTO subscription builders.
    builder.DEEP_CHECK_LIMITS.update(BS_CHECK_LIMITS)
    builder.MIN_BS_SUBSCRIPTION_NODES = 1
    builder.MAX_PROXY_LATENCY_MS = 6000.0
    builder.DEEP_CHECK_CONCURRENCY = 16
    builder.DEEP_CHECK_TIMEOUT = 10.0
    builder.MAX_LIVENESS_CHECKS = 5000

    # Override only in this process. update.py and AUTO are not modified.
    builder.probe_xray_data_plane = probe_bs_data_plane

    connector = aiohttp.TCPConnector(limit=32, ttl_dns_cache=300)
    semaphore = asyncio.Semaphore(8)

    async with aiohttp.ClientSession(
        timeout=builder.REQUEST_TIMEOUT,
        connector=connector,
        trust_env=True,
    ) as session:
        results = await asyncio.gather(
            *(
                builder.fetch_source(session, semaphore, name, url)
                for name, url in BS_SOURCES
            )
        )

    source_nodes = {}
    failed_sources = []

    for name, body, error in results:
        if error or body is None:
            failed_sources.append(name + " (" + (error or "empty response") + ")")
            source_nodes[name] = []
            print("[BS-SOURCE] " + name + ": failed (" + (error or "empty response") + ")")
            continue

        parsed = builder.parse_payload(body)
        valid = []
        seen = set()

        for item in parsed:
            link = str(item or "").strip()
            if not builder.valid_share_link(link):
                continue

            key = builder.normalize_link_key(link)
            if key in seen:
                continue

            seen.add(key)
            valid.append(link)

        source_nodes[name] = valid
        print(
            "[BS-SOURCE] " + name
            + ": parsed=" + str(len(parsed))
            + ", valid_unique=" + str(len(valid))
        )

    total_candidates = sum(len(items) for items in source_nodes.values())
    if total_candidates == 0:
        raise SystemExit(
            "[BS] no valid links received; previous Nova vpn bs was kept. "
            + "Unavailable feeds: " + (", ".join(failed_sources) or "none")
        )

    # The shared Xray helper assumes this optional feed key exists.
    # It stays empty: BS uses only the four explicitly selected sources.
    source_nodes["FastNodes Top"] = []

    # Stage 1: quick endpoint reachability check and latency ranking.
    tcp_checked = await builder.filter_live_source_nodes(source_nodes)

    # Stage 2: require a real HTTPS request through Xray, not just an open port.
    verified = await builder.filter_xray_data_plane_nodes(tcp_checked)

    # Round-robin across the four requested feeds so one large feed cannot
    # consume the entire output. Only verified entries are eligible.
    final_links = []
    seen = set()
    source_lists = [verified.get(name, []) for name, _url in BS_SOURCES]
    max_feed_length = max((len(items) for items in source_lists), default=0)

    for index in range(max_feed_length):
        for feed_links in source_lists:
            if index >= len(feed_links):
                continue

            link = feed_links[index]
            key = builder.normalize_link_key(link)
            if key in seen:
                continue

            seen.add(key)
            final_links.append(link)

            if len(final_links) >= builder.MAX_BS_SUBSCRIPTION_NODES:
                break

        if len(final_links) >= builder.MAX_BS_SUBSCRIPTION_NODES:
            break

    for name, _url in BS_SOURCES:
        print(
            "[BS-RESULT] " + name
            + ": tcp_reachable=" + str(len(tcp_checked.get(name, [])))
            + ", xray_verified=" + str(len(verified.get(name, [])))
        )

    print(
        "[BS] candidates=" + str(total_candidates)
        + ", selected_verified=" + str(len(final_links))
        + "/" + str(builder.MAX_BS_SUBSCRIPTION_NODES)
        + ", sources=" + str(len(BS_SOURCES))
    )

    if not final_links:
        raise SystemExit(
            "[BS] no server passed the real proxy check; previous Nova vpn bs was kept"
        )

    if not builder.refresh_bs_subscription(final_links):
        raise SystemExit("[BS] Nova vpn bs could not be published")

    print(
        "[BS] completed: " + str(len(final_links))
        + " verified servers from the four selected feeds."
    )
    print("[BS] only 'Nova vpn bs' was updated; AUTO files were not touched.")


if __name__ == "__main__":
    asyncio.run(main())
