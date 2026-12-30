"""Minimal UPnP IGD client (standard library only).

Asks the home router to forward a TCP port to this machine so a friend can
join over the internet without manual port forwarding. Works on routers
with UPnP enabled; fails cleanly (with a readable reason) otherwise.
"""

from __future__ import annotations

import re
import socket
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from typing import List, Optional, Tuple
from urllib.parse import urljoin, urlparse

SSDP_ADDR = ("239.255.255.250", 1900)
SEARCH_TARGETS = (
    "urn:schemas-upnp-org:device:InternetGatewayDevice:2",
    "urn:schemas-upnp-org:device:InternetGatewayDevice:1",
    "urn:schemas-upnp-org:service:WANIPConnection:1",
    "urn:schemas-upnp-org:service:WANPPPConnection:1",
)
SERVICE_TYPES = (
    "urn:schemas-upnp-org:service:WANIPConnection:2",
    "urn:schemas-upnp-org:service:WANIPConnection:1",
    "urn:schemas-upnp-org:service:WANPPPConnection:1",
)


class UPnPError(Exception):
    pass


def discover_locations(timeout: float = 2.5) -> List[str]:
    """Send SSDP M-SEARCH and return device-description URLs that answered."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
    s.settimeout(timeout)
    locations: List[str] = []
    try:
        for st in SEARCH_TARGETS:
            msg = ("M-SEARCH * HTTP/1.1\r\n"
                   f"HOST: {SSDP_ADDR[0]}:{SSDP_ADDR[1]}\r\n"
                   'MAN: "ssdp:discover"\r\n'
                   "MX: 2\r\n"
                   f"ST: {st}\r\n\r\n").encode()
            try:
                s.sendto(msg, SSDP_ADDR)
            except OSError:
                pass
        while True:
            try:
                data, _ = s.recvfrom(4096)
            except (socket.timeout, OSError):
                break
            m = re.search(rb"(?im)^location:\s*(\S+)", data)
            if m:
                loc = m.group(1).decode(errors="ignore")
                if loc not in locations and urlparse(loc).scheme == "http":
                    locations.append(loc)
    finally:
        s.close()
    return locations


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1]


def find_control_url(location: str, timeout: float = 4.0) -> Tuple[str, str]:
    """Return (control_url, service_type) of the WAN connection service."""
    with urllib.request.urlopen(location, timeout=timeout) as r:
        root = ET.fromstring(r.read(1_000_000))
    base = location
    for el in root.iter():
        if _strip_ns(el.tag) == "URLBase" and el.text:
            base = el.text.strip()
    found = {}
    for svc in root.iter():
        if _strip_ns(svc.tag) != "service":
            continue
        fields = {_strip_ns(c.tag): (c.text or "").strip() for c in svc}
        st = fields.get("serviceType", "")
        if st in SERVICE_TYPES and fields.get("controlURL"):
            found[st] = urljoin(base, fields["controlURL"])
    for st in SERVICE_TYPES:
        if st in found:
            return found[st], st
    raise UPnPError("router does not offer a WAN connection service")


def _soap(control_url: str, service: str, action: str, args: dict, timeout: float = 4.0) -> dict:
    body_args = "".join(f"<{k}>{v}</{k}>" for k, v in args.items())
    body = ('<?xml version="1.0"?>'
            '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
            's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
            f'<u:{action} xmlns:u="{service}">{body_args}</u:{action}>'
            "</s:Body></s:Envelope>").encode()
    req = urllib.request.Request(control_url, data=body, method="POST", headers={
        "Content-Type": 'text/xml; charset="utf-8"',
        "SOAPAction": f'"{service}#{action}"',
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = r.read(1_000_000)
    except urllib.error.HTTPError as e:
        detail = e.read(100_000).decode(errors="ignore")
        m = re.search(r"<errorDescription>(.*?)</errorDescription>", detail)
        code = re.search(r"<errorCode>(.*?)</errorCode>", detail)
        reason = m.group(1) if m else f"HTTP {e.code}"
        if code:
            reason += f" (code {code.group(1)})"
        raise UPnPError(f"router refused {action}: {reason}") from None
    out = {}
    for el in ET.fromstring(data).iter():
        if len(el) == 0 and el.text is not None:
            out[_strip_ns(el.tag)] = el.text.strip()
    return out


def lan_ip_towards(url: str) -> str:
    host = urlparse(url).hostname or "192.168.1.1"
    port = urlparse(url).port or 80
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((host, port))
        return s.getsockname()[0]
    finally:
        s.close()


class PortMapping:
    """An open router port. Call close() to remove it."""

    def __init__(self, control_url: str, service: str, port: int, external_ip: Optional[str]):
        self.control_url = control_url
        self.service = service
        self.port = port
        self.external_ip = external_ip
        self.closed = False

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        try:
            _soap(self.control_url, self.service, "DeletePortMapping", {
                "NewRemoteHost": "", "NewExternalPort": self.port, "NewProtocol": "TCP"}, timeout=2)
        except (UPnPError, OSError, ET.ParseError):
            pass


def open_port(port: int, description: str = "Modifier Chess",
              locations: Optional[List[str]] = None) -> PortMapping:
    """Forward TCP `port` on the router to this machine. Raises UPnPError."""
    if locations is None:
        locations = discover_locations()
    if not locations:
        raise UPnPError("no UPnP router answered (UPnP may be turned off on the router)")
    last: Optional[Exception] = None
    for loc in locations:
        try:
            control, service = find_control_url(loc)
            internal_ip = lan_ip_towards(control)
            args = {
                "NewRemoteHost": "", "NewExternalPort": port, "NewProtocol": "TCP",
                "NewInternalPort": port, "NewInternalClient": internal_ip,
                "NewEnabled": 1, "NewPortMappingDescription": description,
                "NewLeaseDuration": 0,
            }
            try:
                _soap(control, service, "AddPortMapping", args)
            except UPnPError:
                # Some routers reject permanent leases; retry with a 2-hour lease.
                args["NewLeaseDuration"] = 7200
                _soap(control, service, "AddPortMapping", args)
            ext = None
            try:
                ext = _soap(control, service, "GetExternalIPAddress", {}).get("NewExternalIPAddress")
            except (UPnPError, OSError, ET.ParseError):
                pass
            return PortMapping(control, service, port, ext or None)
        except (UPnPError, OSError, ET.ParseError) as e:
            last = e
    raise UPnPError(str(last) if last else "could not open the port")


def is_private_ip(ip: Optional[str]) -> bool:
    """True if the router's own 'public' address is actually private/CGNAT,
    which means the port is still unreachable from the internet."""
    if not ip:
        return False
    try:
        a, b = (int(x) for x in ip.split(".")[:2])
    except ValueError:
        return False
    return a == 10 or (a == 172 and 16 <= b <= 31) or (a == 192 and b == 168) or \
        (a == 100 and 64 <= b <= 127) or a == 127
