"""Download a video from a direct http(s) URL without SSRF exposure.

Defences:
- Only http and https, only ports 80 and 443, no credentials in the URL.
- The host is resolved here and EVERY address it resolves to must be a
  public unicast address (no loopback, private, link-local, cloud metadata,
  CGNAT, multicast, reserved or IPv4-mapped tricks). One of those checked
  addresses is then used for the TCP connection itself, so a second DNS
  answer (rebinding) can't send the request elsewhere. TLS still verifies
  the certificate against the original host name.
- Redirects are followed by hand, at most 5, and each target goes through
  the same checks.
- Size cap (header and streamed), content-type check, read timeouts and a
  total time cap. The result is then validated with ffprobe like an upload.

Platform pages (YouTube and the like) are not supported: only direct links
to a video file the owner may download.
"""

from __future__ import annotations

import http.client
import ipaddress
import socket
import ssl
import time
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urljoin, urlsplit

MAX_REDIRECTS = 5
ALLOWED_PORTS = {80, 443}
ACCEPTED_TYPES = ("video/", "application/octet-stream", "binary/octet-stream", "application/mp4")
USER_AGENT = "ClipStudio/1 (personal; direct video download)"


class FetchError(ValueError):
    """Message is safe to show the user."""


def ip_is_public(ip: str) -> bool:
    addr = ipaddress.ip_address(ip)
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    if not addr.is_global or addr.is_multicast or addr.is_reserved or addr.is_link_local:
        return False
    if isinstance(addr, ipaddress.IPv4Address) and addr in ipaddress.ip_network("100.64.0.0/10"):
        return False
    return True


def check_url(url: str) -> tuple[str, str, int, str]:
    """Return (scheme, host, port, path?query) or raise FetchError."""
    if len(url) > 2048:
        raise FetchError("URL is too long")
    parts = urlsplit(url.strip())
    if parts.scheme not in ("http", "https"):
        raise FetchError("only http and https links are supported")
    if parts.username or parts.password:
        raise FetchError("links with a user name or password are not allowed")
    host = (parts.hostname or "").strip().rstrip(".")
    if not host:
        raise FetchError("the link has no host name")
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        raise FetchError("the link has an invalid port")
    if port not in ALLOWED_PORTS:
        raise FetchError("only the standard web ports (80 and 443) are allowed")
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    return parts.scheme, host, port, path


def resolve_public(host: str, port: int, allow_ip: Callable[[str], bool] = ip_is_public) -> str:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        raise FetchError("the host name could not be resolved")
    ips = sorted({info[4][0] for info in infos})
    if not ips:
        raise FetchError("the host name could not be resolved")
    if not all(allow_ip(ip) for ip in ips):
        raise FetchError("that address points to a private or reserved network and is blocked")
    return ips[0]


class _PinnedHTTP(http.client.HTTPConnection):
    def __init__(self, host: str, ip: str, port: int, timeout: float):
        super().__init__(host, port, timeout=timeout)
        self._ip = ip

    def connect(self) -> None:
        self.sock = socket.create_connection((self._ip, self.port), self.timeout)


class _PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, host: str, ip: str, port: int, timeout: float):
        super().__init__(host, port, timeout=timeout, context=ssl.create_default_context())
        self._ip = ip

    def connect(self) -> None:
        sock = socket.create_connection((self._ip, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def download(url: str, dest: Path, max_bytes: int, timeout: float = 30, total_seconds: float = 1800,
             progress: Optional[Callable[[int, Optional[int]], None]] = None,
             should_stop: Callable[[], bool] = lambda: False,
             allow_ip: Callable[[str], bool] = ip_is_public) -> dict:
    deadline = time.time() + total_seconds
    current = url
    for _hop in range(MAX_REDIRECTS + 1):
        scheme, host, port, path = check_url(current)
        ip = resolve_public(host, port, allow_ip)
        conn_cls = _PinnedHTTPS if scheme == "https" else _PinnedHTTP
        conn = conn_cls(host, ip, port, timeout)
        try:
            conn.request("GET", path, headers={"User-Agent": USER_AGENT, "Accept": "video/*,*/*;q=0.5",
                                               "Accept-Encoding": "identity"})
            resp = conn.getresponse()
            if resp.status in (301, 302, 303, 307, 308):
                loc = resp.getheader("Location")
                if not loc:
                    raise FetchError("the server sent a redirect without a target")
                current = urljoin(current, loc)
                continue
            if resp.status != 200:
                raise FetchError(f"the server answered {resp.status}")
            ctype = (resp.getheader("Content-Type") or "").split(";")[0].strip().lower()
            if ctype and not ctype.startswith(ACCEPTED_TYPES):
                raise FetchError(f"that link is not a video file (it is {ctype or 'unknown'}); "
                                 "use a direct link to an .mp4, .mov or .webm file")
            length = resp.getheader("Content-Length")
            total = int(length) if length and length.isdigit() else None
            if total is not None and total > max_bytes:
                raise FetchError(f"the file is larger than {max_bytes // (1024 * 1024)} MB")
            got = 0
            with open(dest, "wb") as fh:
                while True:
                    if should_stop():
                        raise FetchError("cancelled")
                    if time.time() > deadline:
                        raise FetchError("the download took too long")
                    chunk = resp.read(1024 * 256)
                    if not chunk:
                        break
                    got += len(chunk)
                    if got > max_bytes:
                        raise FetchError(f"the file is larger than {max_bytes // (1024 * 1024)} MB")
                    fh.write(chunk)
                    if progress:
                        progress(got, total)
            if got == 0:
                raise FetchError("the download was empty")
            name = Path(urlsplit(current).path).name
            return {"bytes": got, "content_type": ctype, "filename": name[-80:] or "video.mp4"}
        except (OSError, http.client.HTTPException) as exc:
            if isinstance(exc, ssl.SSLCertVerificationError):
                raise FetchError("the site's HTTPS certificate is not valid")
            raise FetchError("the download failed (network error)")
        finally:
            conn.close()
    raise FetchError("too many redirects")
