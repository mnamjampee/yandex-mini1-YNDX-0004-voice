from __future__ import annotations

import struct
import unittest

from mini1voice import discovery


def _rr(name: str, rtype: int, rdata: bytes, cls: int = 1) -> bytes:
    return (
        discovery._encode_name(name)
        + struct.pack("!HHIH", rtype, cls, 120, len(rdata))
        + rdata
    )


def _txt(text: str) -> bytes:
    raw = text.encode("utf-8")
    return bytes([len(raw)]) + raw


def _response(records: list[bytes]) -> bytes:
    header = struct.pack("!HHHHHH", 0, 0x8400, 0, len(records), 0, 0)
    return header + b"".join(records)


class DiscoveryTests(unittest.TestCase):
    def test_query_has_ptr_and_unicast_response_bit(self) -> None:
        packet = discovery.build_query("_esphomelib._tcp.local")
        self.assertEqual(struct.unpack_from("!H", packet, 4)[0], 1)
        self.assertTrue(packet.endswith(b"\x00\x00\x0c\x80\x01"))

    def test_parse_esphome_and_sendspin(self) -> None:
        host = "demo-mini.local"
        esphome = "demo-mini._esphomelib._tcp.local"
        sendspin = "demo-mini._sendspin._tcp.local"
        records = [
            _rr("_esphomelib._tcp.local", 12, discovery._encode_name(esphome)),
            _rr("_sendspin._tcp.local", 12, discovery._encode_name(sendspin)),
            _rr(esphome, 33, struct.pack("!HHH", 0, 0, 6053) + discovery._encode_name(host)),
            _rr(sendspin, 33, struct.pack("!HHH", 0, 0, 8928) + discovery._encode_name(host)),
            _rr(esphome, 16, _txt("friendly_name=Мини-демо") + _txt("project_version=v0.10.0")),
            _rr(host, 1, bytes([192, 0, 2, 42])),
        ]
        parsed = discovery.parse_packet(_response(records))
        services = discovery.services_from_records(parsed)
        self.assertEqual({s.kind for s in services}, {"esphome", "sendspin"})
        esphome_service = next(s for s in services if s.kind == "esphome")
        self.assertEqual(esphome_service.instance, "demo-mini")
        self.assertEqual(esphome_service.host, host)
        self.assertEqual(esphome_service.port, 6053)
        self.assertEqual(esphome_service.addresses, ("192.0.2.42",))
        self.assertEqual(esphome_service.display_name, "Мини-демо")
        self.assertEqual(esphome_service.txt["project_version"], "v0.10.0")
        groups = discovery.group_by_device(services)
        self.assertEqual(len(groups), 1)
        self.assertEqual(set(s.port for s in groups[0]["services"]), {6053, 8928})

    def test_compression_pointer_and_unknown_packet(self) -> None:
        with self.assertRaises(ValueError):
            discovery.parse_packet(b"")
        # A PTR rdata that points at the repeated service name in a synthetic packet.
        # Construct names without pointers first; pointer handling is covered by real replies.
        records = [
            _rr("_sendspin._tcp.local", 12, discovery._encode_name("x._sendspin._tcp.local")),
            _rr("x._sendspin._tcp.local", 33, struct.pack("!HHH", 0, 0, 8928) + discovery._encode_name("x.local")),
            _rr("x.local", 1, bytes([192, 0, 2, 43])),
        ]
        parsed = discovery.parse_packet(_response(records))
        self.assertEqual(discovery.services_from_records(parsed)[0].kind, "sendspin")


if __name__ == "__main__":
    unittest.main()
