#!/usr/bin/env python3
"""Local volume bridge for gesture-volume.

Keeps one aioesphomeapi connection to Pulsar on 127.0.0.1:6053 and exposes a
tiny loopback TCP protocol to the Go gesture helper:

    GET      -> OK <percent> | ERR not_ready
    SET 45   -> OK 45        | ERR ...

No Home Assistant and no Wi-Fi are involved.
"""

from __future__ import annotations

import asyncio
import fcntl
import logging
import sys

sys.path.insert(0, "/opt/mini1-aio/site-packages")
from aioesphomeapi import APIClient  # noqa: E402

HOST = "127.0.0.1"
API_PORT = 6053
BRIDGE_PORT = 8766
MEDIA_KEY = 1
KEY_PATH = "/opt/mini1-aio/api_key"
LOCK_PATH = "/tmp/mini1-volume-bridge.lock"

log = logging.getLogger("volume-bridge")


class Bridge:
    def __init__(self) -> None:
        self.client: APIClient | None = None
        self.volume: int | None = None
        self.ready = asyncio.Event()

    def on_state(self, state: object) -> None:
        if getattr(state, "key", None) != MEDIA_KEY:
            return
        volume = getattr(state, "volume", None)
        if volume is None:
            return
        self.volume = max(0, min(100, round(float(volume) * 100)))
        self.ready.set()

    async def connection_loop(self) -> None:
        psk = open(KEY_PATH, encoding="utf-8").read().strip()
        while True:
            stopped = asyncio.Event()

            async def on_stop(_expected: bool) -> None:
                stopped.set()

            cli = APIClient(
                HOST,
                API_PORT,
                None,
                noise_psk=psk,
                client_info="mini1-gesture-volume",
            )
            try:
                await asyncio.wait_for(cli.connect(on_stop=on_stop), 8)
                await asyncio.wait_for(cli.device_info(), 5)
                # aioesphomeapi 16 predates Pulsar's login-free API.
                cli._connection.is_authenticated = True
                await cli.subscribe_states(self.on_state)
                self.client = cli
                log.info("connected to local Pulsar ESPHome API")
                await stopped.wait()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("Pulsar API: %r", exc)
            finally:
                self.client = None
                self.volume = None
                self.ready.clear()
                try:
                    await cli.disconnect()
                except Exception:
                    pass
            await asyncio.sleep(1.0)

    async def _wait_ready(self) -> bool:
        if self.volume is not None:
            return True
        try:
            await asyncio.wait_for(self.ready.wait(), 0.5)
        except asyncio.TimeoutError:
            return False
        return self.volume is not None

    async def handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        response = "ERR bad_request"
        try:
            raw = await asyncio.wait_for(reader.readline(), 2.0)
            parts = raw.decode("ascii", "ignore").strip().split()
            if parts == ["GET"]:
                if await self._wait_ready():
                    response = f"OK {self.volume}"
                else:
                    response = "ERR not_ready"
            elif len(parts) == 2 and parts[0] == "SET":
                try:
                    percent = int(parts[1])
                except ValueError:
                    percent = -1
                if not 0 <= percent <= 100:
                    response = "ERR bad_value"
                elif not await self._wait_ready() or self.client is None:
                    response = "ERR not_ready"
                else:
                    try:
                        await self.client.media_player_command(
                            MEDIA_KEY, volume=percent / 100.0
                        )
                        self.volume = percent
                        response = f"OK {percent}"
                        log.info("SET %d -> OK", percent)
                    except Exception as exc:
                        log.warning("media_player_command: %r", exc)
                        response = "ERR send_failed"
        except asyncio.TimeoutError:
            response = "ERR timeout"
        except Exception as exc:
            log.warning("bridge client: %r", exc)
            response = "ERR bridge"
        finally:
            try:
                writer.write((response + "\n").encode("ascii"))
                await writer.drain()
            finally:
                writer.close()
                try:
                    await writer.wait_closed()
                except Exception:
                    pass


async def run() -> None:
    bridge = Bridge()
    server = await asyncio.start_server(bridge.handle_client, HOST, BRIDGE_PORT)
    log.info("listening on %s:%d", HOST, BRIDGE_PORT)
    connector = asyncio.create_task(bridge.connection_loop())
    try:
        async with server:
            await server.serve_forever()
    finally:
        connector.cancel()
        try:
            await connector
        except asyncio.CancelledError:
            pass


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    lock = open(LOCK_PATH, "w", encoding="utf-8")
    try:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log.warning("already running")
        return 0
    asyncio.run(run())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
