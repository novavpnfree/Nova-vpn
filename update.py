import asyncio, aiohttp

SOURCES = [
    "https://raw.githubusercontent.com/PizdukMod/PizdukVPN/refs/heads/main/sub",
    "https://raw.githubusercontent.com/PizdukMod/PizdukVPN/refs/heads/main/wl",
    "https://sub.vlessfo.ru/vlessforu/working_configs.txt",
    "https://raw.githubusercontent.com/MatinGhanbari/v2ray-configs/main/subscriptions/v2ray/super-sub.txt",
]

HEADER = """#profile-title: Auto Happ
#profile-update-interval: 1
#subscription-autoconnect: 1
#subscription-autoconnect-type: lowestdelay
#subscriptions-sort-type: ping
#autoswitch-on-wifi: switch
"""

async def fetch(session, url):
    try:
        async with session.get(url, timeout=25) as r:
            return await r.text() if r.status == 200 else ""
    except Exception:
        return ""

async def main():
    async with aiohttp.ClientSession() as s:
        texts = await asyncio.gather(*(fetch(s, u) for u in SOURCES))
    nodes = []
    for t in texts:
        for line in t.splitlines():
            line = line.strip()
            if line.startswith(("vless://", "vmess://", "trojan://",
                                "hysteria2://", "hy2://", "ss://")):
                nodes.append(line)
    nodes = sorted(set(nodes))
    with open("happ.txt", "w", encoding="utf-8") as f:
        f.write(HEADER)
        f.write("\n".join(nodes))
    print(f"written {len(nodes)} nodes")

asyncio.run(main())
