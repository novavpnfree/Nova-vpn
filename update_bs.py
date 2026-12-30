#!/usr/bin/env python3
"""Build only NOVA VPN BS from complete source feeds, without probing servers."""

import asyncio

import aiohttp
import update as builder


async def main():
    connector = aiohttp.TCPConnector(limit=16, ttl_dns_cache=300)
    semaphore = asyncio.Semaphore(8)

    # Download every configured feed once. No TCP checks, ping checks, Xray
    # handshakes, proxy tests, sampling, or per-source node limits are used.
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

    failed_sources = []
    source_link_lists = []
    total_valid = 0

    for name, body, error in results:
        if error or body is None:
            failed_sources.append(name + " (" + (error or "empty response") + ")")
            print("[BS-SOURCE] " + name + ": failed (" + (error or "empty response") + ")")
            continue

        parsed = builder.parse_payload(body)
        valid_count = 0
        feed_links = []
        feed_seen = set()

        for item in parsed:
            link = str(item or "").strip()
            if not builder.valid_share_link(link):
                continue

            valid_count += 1
            key = builder.normalize_link_key(link)
            if key in feed_seen:
                continue

            feed_seen.add(key)
            feed_links.append(link)

        total_valid += valid_count
        source_link_lists.append(feed_links)
        print(
            "[BS-SOURCE] " + name
            + ": valid=" + str(valid_count)
            + ", unique_in_feed=" + str(len(feed_links))
        )

    # Do not publish a partial list when any upstream feed is unavailable:
    # that would silently remove all nodes from the failed feed.
    if failed_sources:
        raise SystemExit(
            "[BS] keeping the previous subscription; unavailable feeds: "
            + ", ".join(failed_sources)
        )

    # Fair, deterministic round-robin selection across every configured feed.
    # Deduplicate globally and stop at the hard 300-server ceiling.
    final_links = []
    seen = set()
    max_feed_length = max((len(items) for items in source_link_lists), default=0)
    for index in range(max_feed_length):
        for feed_links in source_link_lists:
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

    print(
        "[BS] selected " + str(len(final_links)) + "/"
        + str(builder.MAX_BS_SUBSCRIPTION_NODES)
        + " unique links from " + str(len(source_link_lists))
        + " configured feeds; valid before dedup=" + str(total_valid)
    )

    if len(final_links) < builder.MIN_BS_SUBSCRIPTION_NODES:
        raise SystemExit(
            "[BS] keeping the previous subscription; only "
            + str(len(final_links)) + " unique valid links were received"
        )

    if not builder.refresh_bs_subscription(final_links):
        raise SystemExit("[BS] Nova vpn bs could not be published")

    print(
        "[BS] completed: " + str(len(final_links))
        + " unique valid links imported from all "
        + str(len(builder.SOURCES))
        + " feeds. No server availability tests were run."
    )
    print("[BS] only Nova vpn bs was updated.")


if __name__ == "__main__":
    asyncio.run(main())
