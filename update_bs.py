#!/usr/bin/env python3
"""Compatibility entry point: use the same verified pipeline for every NOVA profile.

The previous standalone builder copied raw public feed entries into NOVA VPN BS
without availability checks. Keeping this wrapper prevents an accidental return
to publishing unverified servers when this file is run manually.
"""

import asyncio

import update


if __name__ == "__main__":
    asyncio.run(update.main())
