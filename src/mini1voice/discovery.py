"""Small dependency-free mDNS discovery for Pulsar / ESPHome speakers.

Only the two service types advertised by Pulsar are queried.  The parser is
deliberately small and handles DNS name compression, PTR/SRV/A/AAAA/TXT records
from ordinary mDNS replies.
"""

from __future__ import annotations

import socket
import struct
import time
import os
import selectors
import subprocess
from dataclasses import dataclass, field
from typing import Iterable


SERVICE_TYPES = ("_esphomelib._tcp.local", "_sendspin._tcp.local")
_TYPE_A = 1
_TYPE_PTR = 12
_TYPE_TXT = 16
_TYPE_AAAA = 28
_TYPE_SRV = 33
_TYPE_CNAME = 5


@dataclass(frozen=True)
class Service:
    """One advertised service endpoint."""

    service: str
    instance: str
    host: str
    port: int
    addresses: tuple[str, ...] = ()
    txt: dict[str, str] = field(default_factory=dict)

    @property
    def kind(self) -> str:
        return "esphome" if self.service.startswith("_esphomelib.") else "sendspin"

    @property
    def display_name(self) -> str:
        return self.txt.get("friendly_name") or self.txt.get("name") or self.instance


def _service_key(service: str) -> str:
    return service.rstrip(".").lower()


def _encode_name(name: str) -> bytes:
    out = bytearray()
    for label in name.rstrip(".").split("."):
        raw = label.encode("utf-8")
        if not raw or len(raw) > 63:
            raise ValueError(f"invalid DNS label in {name!r}")
        out.append(len(raw))
        out += raw
    out.append(0)
    return bytes(out)


def _decode_name(data: bytes, start: int) -> tuple[str, int]:
    """Return a decompressed name and the offset after its in-place encoding."""
    labels: list[str] = []
    pos = start
    after = start
    jumped = False
    seen: set[int] = set()
    while True:
        if pos >= len(data):
            raise ValueError("truncated DNS name")
        n = data[pos]
        if n == 0:
            pos += 1
            if not jumped:
                after = pos
            break
        if n & 0xC0 == 0xC0:
            if pos + 1 >= len(data):
                raise ValueError("truncated DNS pointer")
            pointer = ((n & 0x3F) << 8) | data[pos + 1]
            if pointer in seen or pointer >= len(data):
                raise ValueError("bad DNS compression pointer")
            seen.add(pointer)
            if not jumped:
                after = pos + 2
                jumped = True
            pos = pointer
            continue
        if n & 0xC0:
            raise ValueError("unsupported DNS label type")
        pos += 1
        if pos + n > len(data):
            raise ValueError("truncated DNS label")
        labels.append(data[pos:pos + n].decode("utf-8", "replace"))
        pos += n
    return ".".join(labels), after


def build_query(service: str) -> bytes:
    """Build an mDNS PTR query with the QU (unicast response) bit set."""
    header = struct.pack("!HHHHHH", 0, 0, 1, 0, 0, 0)
    question = _encode_name(service) + struct.pack("!HH", _TYPE_PTR, 0x8001)
    return header + question


@dataclass(frozen=True)
class Record:
    name: str
    rtype: int
    ttl: int
    value: object


def parse_packet(data: bytes) -> list[Record]:
    """Parse the answer/authority/additional records of one DNS packet."""
    if len(data) < 12:
        raise ValueError("DNS packet too short")
    _ident, flags, qdcount, ancount, nscount, arcount = struct.unpack_from("!HHHHHH", data, 0)
    if flags & 0x8000 == 0:
        raise ValueError("not a DNS response")
    pos = 12
    # Skip questions.  Decoding them also validates their name structures.
    for _ in range(qdcount):
        _, pos = _decode_name(data, pos)
        pos += 4
        if pos > len(data):
            raise ValueError("truncated DNS question")
    records: list[Record] = []
    for _ in range(ancount + nscount + arcount):
        name, pos = _decode_name(data, pos)
        if pos + 10 > len(data):
            raise ValueError("truncated DNS record")
        rtype, rclass, ttl, rdlength = struct.unpack_from("!HHIH", data, pos)
        pos += 10
        rstart, rend = pos, pos + rdlength
        if rend > len(data):
            raise ValueError("truncated DNS rdata")
        value: object = None
        try:
            if rtype == _TYPE_PTR:
                value, _ = _decode_name(data, rstart)
            elif rtype == _TYPE_SRV and rdlength >= 6:
                priority, weight, port = struct.unpack_from("!HHH", data, rstart)
                target, _ = _decode_name(data, rstart + 6)
                value = (priority, weight, port, target)
            elif rtype == _TYPE_A and rdlength == 4:
                value = socket.inet_ntop(socket.AF_INET, data[rstart:rend])
            elif rtype == _TYPE_AAAA and rdlength == 16:
                value = socket.inet_ntop(socket.AF_INET6, data[rstart:rend])
            elif rtype in (_TYPE_TXT, _TYPE_CNAME):
                if rtype == _TYPE_CNAME:
                    value, _ = _decode_name(data, rstart)
                else:
                    value = data[rstart:rend]
        except (ValueError, OSError):
            value = None
        if value is not None:
            records.append(Record(name=name, rtype=rtype, ttl=ttl, value=value))
        pos = rend
    return records


def _parse_txt(raw: bytes) -> dict[str, str]:
    result: dict[str, str] = {}
    pos = 0
    while pos < len(raw):
        n = raw[pos]
        pos += 1
        item = raw[pos:pos + n]
        pos += n
        if not item:
            continue
        text = item.decode("utf-8", "replace")
        key, _, value = text.partition("=")
        result[key.lower()] = value
    return result


def services_from_records(records: Iterable[Record], source: str = "") -> list[Service]:
    """Combine PTR, SRV, TXT and address records into service endpoints."""
    wanted = {_service_key(s) for s in SERVICE_TYPES}
    by_name: dict[str, list[Record]] = {}
    ptr_records: list[Record] = []
    for rec in records:
        key = rec.name.rstrip(".").lower()
        by_name.setdefault(key, []).append(rec)
        if rec.rtype == _TYPE_PTR and key in wanted:
            ptr_records.append(rec)

    addresses_by_name: dict[str, list[str]] = {}
    for key, recs in by_name.items():
        addresses: list[str] = []
        for rec in recs:
            if rec.rtype == _TYPE_A and isinstance(rec.value, str):
                addresses.append(rec.value)
            elif rec.rtype == _TYPE_AAAA and isinstance(rec.value, str):
                # Prefer global/ULA IPv6 over link-local if an A record is absent.
                addresses.append(rec.value.split("%", 1)[0])
        if addresses:
            addresses_by_name[key] = list(dict.fromkeys(addresses))

    found: list[Service] = []
    seen: set[tuple[str, str]] = set()
    for ptr in ptr_records:
        service = ptr.name.rstrip(".").lower()
        full_instance = str(ptr.value).rstrip(".")
        suffix = "." + service
        instance = full_instance[:-len(suffix)] if full_instance.lower().endswith(suffix) else full_instance
        k = full_instance.lower()
        if (service, k) in seen:
            continue
        seen.add((service, k))
        srvs = [r for r in by_name.get(k, []) if r.rtype == _TYPE_SRV]
        txts = [r for r in by_name.get(k, []) if r.rtype == _TYPE_TXT]
        if not srvs:
            continue
        _priority, _weight, port, target = srvs[0].value  # type: ignore[misc]
        target = str(target).rstrip(".")
        txt: dict[str, str] = {}
        for rec in txts:
            if isinstance(rec.value, bytes):
                txt.update(_parse_txt(rec.value))
        addresses = addresses_by_name.get(target.lower(), [])
        if not addresses and source:
            addresses = [source]
        found.append(Service(
            service=service,
            instance=instance,
            host=target,
            port=int(port),
            addresses=tuple(addresses),
            txt=txt,
        ))
    # Stable order: ESPHome first, then Sendspin, then name.
    return sorted(found, key=lambda s: (SERVICE_TYPES.index(s.service) if s.service in SERVICE_TYPES else 99, s.instance.lower()))


def local_ipv4_addresses() -> list[str]:
    """Best-effort list of local IPv4 addresses.

    Windows' getaddrinfo(hostname) normally returns every interface.  On POSIX
    hosts it may only return 127.0.1.1, so ``ip -4 -o addr`` is used as an
    additional source when present.  The helper never scans external networks.
    """
    found: set[str] = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.add(info[4][0])
    except OSError:
        pass
    if os.name != "nt":
        try:
            out = subprocess.check_output(["ip", "-4", "-o", "addr", "show"], text=True, timeout=2)
            import re
            for match in re.finditer(r"\binet\s+(\d+\.\d+\.\d+\.\d+)/", out):
                found.add(match.group(1))
        except (OSError, subprocess.SubprocessError):
            pass
    return sorted(ip for ip in found if not ip.startswith("127."))


def discover(timeout: float = 4.0, *, socket_factory=socket.socket) -> list[Service]:
    """Find Pulsar/ESPHome services via mDNS.

    QU questions ask responders to send the answer to the querying UDP port,
    so this does not need to bind:5353 or touch the system Bonjour service.
    """
    if timeout <= 0:
        raise ValueError("timeout must be positive")
    sockets: list[socket.socket] = []
    packets: list[tuple[bytes, str]] = []
    selector = selectors.DefaultSelector()
    try:
        for ip in local_ipv4_addresses():
            try:
                sock = socket_factory(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(ip))
                sock.bind((ip, 0))
                sock.setblocking(False)
                for service in SERVICE_TYPES:
                    sock.sendto(build_query(service), ("224.0.0.251", 5353))
                sockets.append(sock)
                selector.register(sock, selectors.EVENT_READ)
            except OSError:
                try:
                    sock.close()
                except (NameError, OSError):
                    pass
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and selector.get_map():
            events = selector.select(timeout=max(0.0, deadline - time.monotonic()))
            for key, _ in events:
                sock = key.fileobj
                try:
                    while True:
                        data, addr = sock.recvfrom(9000)
                        packets.append((data, addr[0]))
                except (BlockingIOError, OSError):
                    pass
    finally:
        for sock in sockets:
            selector.unregister(sock)
            sock.close()
        selector.close()

    records: list[Record] = []
    sources: list[str] = []
    for data, source in packets:
        try:
            records.extend(parse_packet(data))
            sources.append(source)
        except ValueError:
            continue
    services: list[Service] = []
    # Parse packets together (records are often spread over several replies),
    # while also retaining the source address for responders that omit A.
    for source in dict.fromkeys(sources):
        services.extend(services_from_records(records, source=source))
    # All responses usually share addresses; keep unique endpoints.
    unique: dict[tuple[str, str, str, int], Service] = {}
    for svc in services:
        unique[(svc.service, svc.instance.lower(), svc.host.lower(), svc.port)] = svc
    # Merge addresses found from multiple source packets.
    merged: list[Service] = []
    for svc in unique.values():
        all_addresses: list[str] = list(svc.addresses)
        for other in services:
            if other.service == svc.service and other.instance.lower() == svc.instance.lower() and other.host.lower() == svc.host.lower():
                all_addresses.extend(other.addresses)
        merged.append(Service(
            service=svc.service,
            instance=svc.instance,
            host=svc.host,
            port=svc.port,
            addresses=tuple(dict.fromkeys(all_addresses)),
            txt=svc.txt,
        ))
    return sorted(merged, key=lambda s: (0 if s.kind == "esphome" else 1, s.instance.lower(), s.port))


def group_by_device(services: Iterable[Service]) -> list[dict[str, object]]:
    """Group ESPHome and Sendspin announcements that probably belong together."""
    by_instance: dict[str, list[Service]] = {}
    for svc in services:
        by_instance.setdefault(svc.host.lower(), []).append(svc)
    out: list[dict[str, object]] = []
    for _host, items in by_instance.items():
        addresses: list[str] = []
        for item in items:
            addresses.extend(item.addresses)
        out.append({
            "instance": items[0].instance,
            "name": items[0].display_name,
            "addresses": list(dict.fromkeys(addresses)),
            "services": items,
        })
    return sorted(out, key=lambda d: str(d["instance"]).lower())
