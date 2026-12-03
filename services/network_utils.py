"""Local Wi-Fi IPv4 discovery and QR code generation."""

from __future__ import annotations

import io
import ipaddress
import socket
from typing import Any

import qrcode


def _ip_priority_key(ip: str, primary_udp_ip: str | None) -> tuple[int, str]:
    """Rank LAN IPv4 addresses so real Wi-Fi/Ethernet LAN IPs appear first."""
    if primary_udp_ip and ip == primary_udp_ip:
        return (0, ip)
    try:
        addr = ipaddress.ip_address(ip)
        if addr.is_loopback or addr.is_link_local:
            return (99, ip)
        # Prefer standard home/shop router Wi-Fi subnets
        if ip.startswith("192.168."):
            # Deprioritize common VirtualBox host-only subnet 192.168.56.x
            if ip.startswith("192.168.56."):
                return (5, ip)
            return (1, ip)
        if ip.startswith("10."):
            return (2, ip)
        if ip.startswith("172."):
            second = int(ip.split(".")[1])
            if 16 <= second <= 31:
                return (3, ip)
        return (4, ip)
    except ValueError:
        return (99, ip)


def _udp_probe_ip() -> str | None:
    """Query OS routing table via non-blocking UDP connect to discover primary LAN IP."""
    for target in ("8.8.8.8", "192.168.1.1", "10.0.0.1"):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.settimeout(0.2)
            sock.connect((target, 80))
            ip = sock.getsockname()[0]
            if ip and not ip.startswith("127.") and not ip.startswith("169.254."):
                return ip
        except OSError:
            continue
        finally:
            sock.close()
    return None


def detect_local_ipv4_addresses() -> list[str]:
    """Return all usable local IPv4 addresses sorted by best LAN Wi-Fi likelihood."""
    primary = _udp_probe_ip()
    found: set[str] = set()
    if primary:
        found.add(primary)

    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
        for info in infos:
            ip = info[4][0]
            if ip and not ip.startswith("127.") and not ip.startswith("169.254."):
                found.add(ip)
    except OSError:
        pass

    if not found:
        return ["127.0.0.1"]

    return sorted(found, key=lambda ip: _ip_priority_key(ip, primary))


def get_shop_network_info(port: int, preferred_ip: str = "") -> dict[str, Any]:
    """Return detected IP, active URL, and all candidate LAN IPs."""
    candidates = detect_local_ipv4_addresses()
    pref = (preferred_ip or "").strip()
    active_ip = pref if pref and pref in candidates else candidates[0]
    if pref and pref not in candidates:
        # Allow manual custom IP if admin explicitly typed one
        try:
            ipaddress.ip_address(pref)
            active_ip = pref
        except ValueError:
            active_ip = candidates[0]

    port_suffix = "" if int(port) == 80 else f":{int(port)}"
    local_url = f"http://{active_ip}{port_suffix}"
    return {
        "active_ip": active_ip,
        "detected_ip": candidates[0],
        "preferred_ip": pref,
        "available_ips": candidates,
        "port": int(port),
        "local_url": local_url,
    }


def generate_qr_png_bytes(url: str, box_size: int = 8, border: int = 2) -> bytes:
    """Generate a high-contrast PNG QR code for the given URL."""
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=max(3, min(16, int(box_size))),
        border=max(1, min(6, int(border))),
    )
    qr.add_data(url)
    qr.make(fit=True)
    img = qr.make_image(fill_color="#0F172A", back_color="#FFFFFF")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()
