#!/usr/bin/env python3
"""Build and publish only the NOVA VPN BS Happ subscription."""

import asyncio

import aiohttp
import update as builder


BS_MAX_NODES = 180
BS_DEEP_CHECK_LIMITS = {
    "Pizduk sub": 160,
    "VLESSFORU": 1000,
    "Pozor": 240,
    "Free Nodes": 160,
    "Pizduk whitelist": 256,
    "Pizduk whitelist auto2": 256,
    "V2RayAggregator": 400,
    "NoMoreWalls": 256,
}
PIZDUK_TCP_FALLBACK_SOURCES = (
    "Pizduk whitelist",
    "Pizduk whitelist auto2",
)
PIZDUK_SOURCE_URLS = {
    "Pizduk whitelist": "https://raw.githubusercontent.com/PizdukMod/PizdukVPN/refs/heads/main/wl",
    "Pizduk whitelist auto2": "https://raw.githubusercontent.com/PizdukMod/PizdukVPN/refs/heads/main/wl.auto2",
}
BS_SOURCE_ORDER = [
    "Pizduk sub",
    "VLESSFORU",
    "Pozor",
    "Free Nodes",
] + list(builder.BS_EXTRA_SOURCE_NAMES)

BS_PER_SOURCE_QUOTAS = {
    "cdn": 5,
    "reality": 6,
    "hysteria": 0,
    "other": 4,
}


def collect_bs_links(verified_source_nodes, tcp_source_nodes):
    """Select all verified nodes first, then TCP-reachable Pizduk fallback nodes."""
    pools = {}
    links_by_identity = {}
    all_nodes_by_identity = {}
    verified_identities = set()

    for source_name in BS_SOURCE_ORDER:
        source_pool = []
        links = verified_source_nodes.get(source_name, [])

        for index, link in enumerate(links, start=1):
            outbound = builder.share_uri_to_xray(link, source_name, index)
            if outbound is None or not builder.is_cross_platform_xray_node(outbound):
                continue

            identity = builder.xray_node_identity(outbound)
            if identity is None or identity in all_nodes_by_identity:
                continue

            outbound["_nova_latency_ms"] = builder.LIVE_LATENCY_BY_KEY.get(
                builder.normalize_link_key(link), 1e9
            )
            source_pool.append(outbound)
            all_nodes_by_identity[identity] = outbound
            links_by_identity[identity] = link
            verified_identities.add(identity)

        pools[source_name] = source_pool
        print(
            "[BS] " + source_name
            + ": fully HTTPS-probe verified=" + str(len(source_pool))
        )

    selected = []
    selected_identities = set()

    # Preserve a starter allocation from each verified source.
    for source_name in BS_SOURCE_ORDER:
        source_selected = builder.select_xray_nodes(
            pools.get(source_name, []),
            BS_PER_SOURCE_QUOTAS,
        )
        for _category, outbound in source_selected:
            identity = builder.xray_node_identity(outbound)
            if identity is None or identity in selected_identities:
                continue
            selected_identities.add(identity)
            selected.append(outbound)
            if len(selected) >= BS_MAX_NODES:
                break
        if len(selected) >= BS_MAX_NODES:
            break

    selected_links = []
    for outbound in selected:
        identity = builder.xray_node_identity(outbound)
        link = links_by_identity.get(identity)
        if link:
            selected_links.append(link)

    # Keep both requested Pizduk feeds visible in the BS profile when their
    # TCP endpoint responds, even if the public runner cannot complete HTTPS.
    # These are marked clearly as TCP-only rather than falsely called verified.
    fallback_seen = set(verified_identities)
    pizduk_fallback_links = []
    for source_name in PIZDUK_TCP_FALLBACK_SOURCES:
        source_links = tcp_source_nodes.get(source_name, [])
        source_added = 0
        for index, link in enumerate(source_links, start=1):
            outbound = builder.share_uri_to_xray(link, source_name, index)
            if outbound is None or not builder.is_cross_platform_xray_node(outbound):
                continue

            identity = builder.xray_node_identity(outbound)
            if identity is None or identity in fallback_seen:
                continue

            fallback_seen.add(identity)
            pizduk_fallback_links.append(link)
            source_added += 1

        print(
            "[BS] " + source_name
            + ": TCP-only fallback candidates=" + str(source_added)
        )

    added_fallback = 0
    for link in pizduk_fallback_links:
        if len(selected_links) >= BS_MAX_NODES:
            break
        if "#" in link:
            base, fragment = link.rsplit("#", 1)
            marked = base + "#" + fragment + "%20%5BPIZDUK%20TCP-only%5D"
        else:
            marked = link + "#PIZDUK%20TCP-only"
        selected_links.append(marked)
        added_fallback += 1

    # Fill remaining capacity with every other fully verified candidate,
    # keeping the complete VLESSFORU scan eligible for selection.
    if len(selected_links) < BS_MAX_NODES:
        remaining = [
            outbound
            for identity, outbound in all_nodes_by_identity.items()
            if identity not in selected_identities
        ]
        remaining.sort(
            key=lambda node: float(node.get("_nova_latency_ms", 1e9))
        )

        for outbound in remaining:
            identity = builder.xray_node_identity(outbound)
            if identity is None or identity in selected_identities:
                continue
            selected_identities.add(identity)
            link = links_by_identity.get(identity)
            if link:
                selected_links.append(link)
            if len(selected_links) >= BS_MAX_NODES:
                break

    # Deduplicate by connection identity while retaining the Pizduk source labels.
    final_links = []
    final_seen = set()
    for link in selected_links:
        key = builder.normalize_link_key(link)
        if key in final_seen:
            continue
        final_seen.add(key)
        final_links.append(link)

    print(
        "[BS] final selection=" + str(len(final_links))
        + "/" + str(BS_MAX_NODES)
        + "; Pizduk TCP-only added=" + str(added_fallback)
        + "; VLESSFORU full scan limit="
        + str(BS_DEEP_CHECK_LIMITS["VLESSFORU"])
    )
    return final_links


async def main():
    connector = aiohttp.TCPConnector(limit=12, ttl_dns_cache=300)
    semaphore = asyncio.Semaphore(8)

    source_nodes = {}
    failed_sources = []

    async with aiohttp.ClientSession(
        timeout=builder.REQUEST_TIMEOUT,
        connector=connector,
        trust_env=True,
    ) as session:
        results = await asyncio.gather(
            *(
                builder.fetch_source(session, semaphore, name, url)
                for name, url in builder.SOURCES
            )
        )

    for name, body, error in results:
        if error or body is None:
            source_nodes[name] = []
            failed_sources.append((name, error or "empty response"))
            print("[BS-SOURCE] " + name + ": failed (" + (error or "empty response") + ")")
            continue

        candidates = builder.parse_payload(body)
        valid = [
            item.strip()
            for item in candidates
            if builder.valid_share_link(item.strip())
        ]
        source_nodes[name] = valid
        print(
            "[BS-SOURCE] " + name
            + ": valid links=" + str(len(valid))
            + ", bytes=" + str(len(body.encode("utf-8")))
        )

    configured_sources = dict(builder.SOURCES)
    for source_name, source_url in PIZDUK_SOURCE_URLS.items():
        if configured_sources.get(source_name) != source_url:
            raise SystemExit("[BS] required Pizduk source missing or changed: " + source_name)
    if "VLESSFORU" not in configured_sources:
        raise SystemExit("[BS] VLESSFORU source is missing")

    # Save TCP-reachable candidates before the deeper HTTPS probe.
    tcp_source_nodes = await builder.filter_live_source_nodes(source_nodes)

    # The larger candidate budget is local to this BS-only updater.
    # VLESSFORU is scanned without the previous 120-node ceiling.
    builder.DEEP_CHECK_LIMITS = BS_DEEP_CHECK_LIMITS
    verified_source_nodes = await builder.filter_xray_data_plane_nodes(tcp_source_nodes)

    selected_links = collect_bs_links(verified_source_nodes, tcp_source_nodes)
    if len(selected_links) < builder.MIN_BS_SUBSCRIPTION_NODES:
        print(
            "[BS] not replacing the existing profile: only "
            + str(len(selected_links))
            + " fully verified servers; minimum is "
            + str(builder.MIN_BS_SUBSCRIPTION_NODES)
        )
        return

    if not builder.refresh_bs_subscription(selected_links):
        raise SystemExit("NOVA VPN BS could not be published")

    if failed_sources:
        print(
            "[BS] updated using available feeds; failed sources: "
            + ", ".join(name for name, _error in failed_sources)
        )

    print("[BS] completed. Only Nova vpn bs was updated.")
    print("[BS] required Pizduk sources: wl + wl.auto2; full VLESSFORU scan enabled")


if __name__ == "__main__":
    asyncio.run(main())
