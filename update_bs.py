#!/usr/bin/env python3
"""Build only NOVA VPN BS from the four selected feeds and verify real proxy traffic."""

import asyncio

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


async def main():
    # Keep BS independent from the standard and AUTO subscription builders.
    builder.DEEP_CHECK_LIMITS.update(BS_CHECK_LIMITS)
    builder.MIN_BS_SUBSCRIPTION_NODES = 1
    builder.MAX_PROXY_LATENCY_MS = 3500.0
    builder.DEEP_CHECK_CONCURRENCY = 16
    builder.DEEP_CHECK_TIMEOUT = 8.0
    builder.MAX_LIVENESS_CHECKS = 5000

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
