#!/usr/bin/env python3
"""Build only NOVA VPN BS from every valid entry in the four selected feeds.

This is an import-all parser: it validates URI structure and removes duplicates,
but deliberately does not run TCP, TLS, ping, Xray, or data-plane checks.
"""

import asyncio

import aiohttp
import update as builder


BS_SOURCES = [
    ("VLESSFORU", "https://sub.vlessfo.ru/vlessforu/working_configs.txt"),
    ("Pozor", "https://pozor.bond/sub/h4hzbsee53be"),
    ("Pizduk whitelist", "https://raw.githubusercontent.com/PizdukMod/PizdukVPN/refs/heads/main/wl"),
    ("Bunker Premium", "https://hub.mos.ru/akelladejavu/bunker-premium/-/raw/main/pass_b64.txt"),
]

# Remove the old 300-node ceiling. Keep a high emergency ceiling so malformed
# or unexpectedly huge upstream feeds cannot create an unbounded subscription.
BS_MAX_NODES = 2000


async def main():
    # These settings are local to this process and affect only "Nova vpn bs".
    builder.MIN_BS_SUBSCRIPTION_NODES = 1
    builder.MAX_BS_SUBSCRIPTION_NODES = BS_MAX_NODES

    connector = aiohttp.TCPConnector(limit=24, ttl_dns_cache=300)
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

    source_link_lists = []
    failed_sources = []
    total_parsed = 0
    total_valid = 0

    for name, body, error in results:
        if error or body is None:
            failed_sources.append(name + " (" + (error or "empty response") + ")")
            print("[BS-SOURCE] " + name + ": failed (" + (error or "empty response") + ")")
            continue

        parsed = builder.parse_payload(body)
        valid_links = []
        source_seen = set()

        for item in parsed:
            link = str(item or "").strip()
            if not builder.valid_share_link(link):
                continue

            key = builder.normalize_link_key(link)
            if key in source_seen:
                continue

            source_seen.add(key)
            valid_links.append(link)

        total_parsed += len(parsed)
        total_valid += len(valid_links)
        source_link_lists.append((name, valid_links))

        print(
            "[BS-SOURCE] " + name
            + ": parsed=" + str(len(parsed))
            + ", valid_unique=" + str(len(valid_links))
        )

    # Do not silently publish an incomplete list if any requested source is
    # unavailable or empty. Preserve the previous file instead.
    empty_sources = [
        name for name, links in source_link_lists if not links
    ]
    failed_sources.extend(name + " (no valid links)" for name in empty_sources)

    if failed_sources or len(source_link_lists) != len(BS_SOURCES):
        raise SystemExit(
            "[BS] keeping the previous subscription; incomplete sources: "
            + ", ".join(failed_sources)
        )

    # Add every unique valid link from every source. No sampling or health tests.
    final_links = []
    global_seen = set()
    duplicates = 0

    for name, links in source_link_lists:
        added_from_source = 0
        for link in links:
            key = builder.normalize_link_key(link)
            if key in global_seen:
                duplicates += 1
                continue
            global_seen.add(key)
            final_links.append(link)
            added_from_source += 1

        print(
            "[BS-IMPORT] " + name
            + ": imported=" + str(added_from_source)
            + ", source_unique=" + str(len(links))
        )

    if not final_links:
        raise SystemExit("[BS] no valid servers found; previous subscription was kept")

    if len(final_links) > BS_MAX_NODES:
        raise SystemExit(
            "[BS] received " + str(len(final_links))
            + " unique links, exceeding safety ceiling "
            + str(BS_MAX_NODES)
            + "; previous subscription was kept"
        )

    if not builder.refresh_bs_subscription(final_links):
        raise SystemExit("[BS] Nova vpn bs could not be published")

    print(
        "[BS] completed: imported all " + str(len(final_links))
        + " unique structurally valid links from "
        + str(len(source_link_lists)) + " sources"
        + "; parsed=" + str(total_parsed)
        + "; valid_before_global_dedup=" + str(total_valid)
        + "; duplicates_removed=" + str(duplicates)
    )
    print("[BS] availability was not tested; some imported servers may be offline.")
    print("[BS] only 'Nova vpn bs' was updated; AUTO files were not touched.")


if __name__ == "__main__":
    asyncio.run(main())
