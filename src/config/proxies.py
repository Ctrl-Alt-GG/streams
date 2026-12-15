import functools
import ipaddress
import logging

from django.conf import settings
from django.http import HttpRequest

logger = logging.getLogger(__name__)

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network


def _parse_ip(raw: str) -> IPAddress | None:
    try:
        address = ipaddress.ip_address(raw.strip())
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


@functools.lru_cache(maxsize=16)
def _trusted_networks(entries: tuple[str, ...]) -> tuple[IPNetwork, ...]:
    networks: list[IPNetwork] = []
    for entry in entries:
        text = entry.strip()
        if not text:
            continue
        try:
            network = ipaddress.ip_network(text, strict=False)
        except ValueError:
            continue
        networks.append(network)
    return tuple(networks)


def is_trusted_proxy(remote_addr: str) -> bool:
    """Return True if `remote_addr` belongs to one of `TRUSTED_PROXIES` (IP or CIDR)."""
    address = _parse_ip(remote_addr)
    if address is None:
        return False
    networks = _trusted_networks(tuple(settings.TRUSTED_PROXIES))
    return any(address.version == network.version and address in network for network in networks)


class TrustedProxyMiddleware:
    """
    Guard proxy forwarding headers before Django's SecurityMiddleware runs.

    - Removes `HTTP_X_FORWARDED_PROTO` when `REMOTE_ADDR` is not in `TRUSTED_PROXIES`, so an
      untrusted direct peer (such as a container on an internal Docker network) cannot spoof
      HTTPS to bypass `SECURE_SSL_REDIRECT` on `/admin/`.
    - Logs a warning if `X-Forwarded-For` arrives from an untrusted peer, surfacing a
      `TRUSTED_PROXIES` mismatch before it collapses all visitor IPs into one lockout bucket.
    """

    def __init__(self, get_response) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest):
        remote = request.META.get("REMOTE_ADDR", "")
        if not is_trusted_proxy(remote):
            request.META.pop("HTTP_X_FORWARDED_PROTO", None)
            if request.META.get("HTTP_X_FORWARDED_FOR"):
                logger.warning(
                    "untrusted_forwarded_for remote_addr=%s",
                    remote.replace("\r", "").replace("\n", ""),
                )
        return self.get_response(request)


def client_ip_address(request: HttpRequest) -> str:
    """
    Determine the visitor's IP address for rate-limiting admin logins.

    When `REMOTE_ADDR` is in `TRUSTED_PROXIES` (supporting single IPs, CIDR ranges, and
    IPv4-mapped IPv6 normalization), read `X-Forwarded-For` right-to-left and pick the first
    valid address that is not itself a trusted proxy (falling back to the rightmost valid entry).
    Untrusted peers always resolve to their own socket address.
    """
    remote = request.META.get("REMOTE_ADDR", "")
    remote_ip = _parse_ip(remote)
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if remote_ip is not None and is_trusted_proxy(remote) and forwarded:
        rightmost_valid: IPAddress | None = None
        for part in reversed(forwarded.split(",")):
            parsed = _parse_ip(part)
            if parsed is None:
                break
            if rightmost_valid is None:
                rightmost_valid = parsed
            if not is_trusted_proxy(str(parsed)):
                return str(parsed)
        if rightmost_valid is not None:
            return str(rightmost_valid)
    return str(remote_ip) if remote_ip is not None else remote
