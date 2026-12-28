#!/usr/bin/env python3
"""Build and publish only the NOVA VPN BS Happ subscription."""

import asyncio

import aiohttp
import update as builder


BS_MAX_NODES = 120
BS_DEEP_CHECK_LIMITS = {
    "Pizduk sub": 80,
    "VLESSFORU": 120,
    "Pozor": 120,
    "Free Nodes": 80,
    "Pizduk whitelist": 48,
    "Pizduk whitelist auto2": 48,
    "V2RayAggregator": 160,
    "NoMoreWalls": 120,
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


def collect_bs_links(source_nodes):
    """Select up to 120 distinct, cross-platform, deeply verified BS servers."""
    pools = {}
    links_by_identity = {}
    all_nodes_by_identity = {}

    for source_name in BS_SOURCE_ORDER:
        source_pool = []
        links = source_nodes.get(source_name, [])

        for index, link in enumerate(links, start=1):
            outbound = builder.share_uri_to_xray(link, source_name, index)
            if outbound is None or not builder.is_cross_platform_xray_node(outbound):
                continue

            identity = builder.xray_node_identity(outbound)
            if identity is None or identity in all_nodes_by_identity:
                continue

            outbound["_nova_latency_ms"] = builder.LIVE_LATENCY_BY_KEY.get(
                builder.normalize_link_key(link),
                1e9,
            )
            source_pool.append(outbound)
            all_nodes_by_identity[identity] = outbound
            links_by_identity[identity] = link

        pools[source_name] = source_pool
        print(
            "[BS] " + source_name
            + ": data-plane-verified unique nodes=" + str(len(source_pool))
        )

    selected = []
    selected_identities = set()

    # Reserve a quota for each source first, then fill from the fastest
    # remaining servers that passed the real HTTPS proxy check.
    for source_name in BS_SOURCE_ORDER:
        source_selected = builder.select_xray_nodes(
            pools.get(source_name, []),
            BS_PER_SOURCE_QUOTAS,
        )
        added = 0
        for _category, outbound in source_selected:
            identity = builder.xray_node_identity(outbound)
            if identity is None or identity in selected_identities:
                continue
            selected_identities.add(identity)
            selected.append(outbound)
            added += 1
            if len(selected) >= BS_MAX_NODES:
                break

        print("[BS] " + source_name + ": selected=" + str(added))
        if len(selected) >= BS_MAX_NODES:
            break

    if len(selected) < BS_MAX_NODES:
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
            selected.append(outbound)
            if len(selected) >= BS_MAX_NODES:
                break

    selected.sort(
        key=lambda node: float(node.get("_nova_latency_ms", 1e9))
    )

    selected_links = []
    for outbound in selected:
        identity = builder.xray_node_identity(outbound)
        link = links_by_identity.get(identity)
        if link:
            selected_links.append(link)

    print(
        "[BS] final selection="
        + str(len(selected_links))
        + "/" + str(BS_MAX_NODES)
        + " unique data-plane-verified servers"
    )
    return selected_links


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

    # First reject endpoints with no reachable TCP/TLS listener.
    source_nodes = await builder.filter_live_source_nodes(source_nodes)

    # The larger candidate budget is local to this BS-only workflow.
    builder.DEEP_CHECK_LIMITS = BS_DEEP_CHECK_LIMITS
    source_nodes = await builder.filter_xray_data_plane_nodes(source_nodes)

    selected_links = collect_bs_links(source_nodes)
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

    print("[BS] completed. Other NOVA VPN subscriptions were not touched.")


if __name__ == "__main__":
    asyncio.run(main())
