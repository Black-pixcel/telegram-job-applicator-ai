"""Public HTTPS text only. No redirects, browser, cookies or document parsing."""
import http.client
import ipaddress
import os
import socket
import ssl
import threading
import time
from concurrent.futures import Future, TimeoutError as FutureTimeout
from dataclasses import dataclass
from types import SimpleNamespace
from urllib.parse import urlsplit, urlunsplit

from vacancy_pipeline.dedup import safe_url

DOCUMENTS = {"application/pdf", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}


class FetchError(ValueError):
    def __init__(self, status, **context):
        super().__init__(status)


DNS_SLOTS = threading.BoundedSemaphore(16)


@dataclass
class HTTPResult:
    status: int
    headers: dict
    body: bytes = b""


def public_ip(address):
    ip = ipaddress.ip_address(address)
    return (ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_link_local)
            and not (ip.version == 6 and (
                ip.ipv4_mapped or ip.sixtofour or ip.teredo
                or ip in ipaddress.ip_network("64:ff9b::/96")
                or ip in ipaddress.ip_network("64:ff9b:1::/48")
                or ip in ipaddress.ip_network("fec0::/10")
            )))


def deadline(seconds):
    expires = time.monotonic() + seconds

    def remaining():
        left = expires - time.monotonic()
        if left <= 0:
            raise FetchError("timeout")
        return left

    return remaining


def resolve_public(host, port, remaining, resolver=None):
    resolver = resolver or socket.getaddrinfo
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal", ".home.arpa")):
        raise FetchError("security_blocked")
    if not DNS_SLOTS.acquire(timeout=remaining()):
        raise FetchError("timeout")
    result = Future()

    def resolve():
        try:
            result.set_result(resolver(host, port, type=socket.SOCK_STREAM))
        except Exception as exc:
            result.set_exception(exc)
        finally:
            DNS_SLOTS.release()

    threading.Thread(target=resolve, daemon=True).start()
    try:
        entries = result.result(timeout=remaining())
    except FutureTimeout:
        raise FetchError("timeout") from None
    except OSError:
        raise FetchError("network_error") from None
    if not entries or any(not public_ip(item[4][0]) for item in entries):
        raise FetchError("security_blocked")
    family, _, _, _, address = entries[0]
    return family, address


def _wrap_https_socket(sock, host):
    # create_default_context would otherwise write session keys to this path.
    if os.environ.get("SSLKEYLOGFILE"):
        raise FetchError("security_blocked")
    context = ssl.create_default_context()
    default_floor = context.minimum_version
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    if default_floor > context.minimum_version:
        context.minimum_version = default_floor
    return context.wrap_socket(sock, server_hostname=host, do_handshake_on_connect=False)


def _pinned_request(url, headers, remaining, settings, *, resolver=None):
    parsed = urlsplit(url)
    host = parsed.hostname
    port = 443 if parsed.scheme == "https" else 80
    family, address = resolve_public(host, port, remaining, resolver)
    if family not in {socket.AF_INET, socket.AF_INET6} or address[1] != port:
        raise FetchError("security_blocked")
    client = http.client.HTTPConnection(host, port, timeout=remaining())
    sock = socket.socket(family, socket.SOCK_STREAM)
    active_socket = [sock]

    def expire():
        try:
            active_socket[0].shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    timer = threading.Timer(remaining(), expire)
    timer.daemon = True
    timer.start()
    try:
        sock.settimeout(remaining())
        sock.connect(address)
        peer = ipaddress.ip_address(sock.getpeername()[0])
        if peer != ipaddress.ip_address(address[0]) or not public_ip(str(peer)):
            raise FetchError("security_blocked")
        if parsed.scheme == "https":
            # Keep the socket reachable by the deadline timer during the handshake.
            sock = _wrap_https_socket(sock, host)
            active_socket[0] = sock
            sock.settimeout(remaining())
            sock.do_handshake()
        client.sock = sock
        target = urlunsplit(("", "", parsed.path, parsed.query, ""))
        client.request("GET", target, headers=headers | {
            "Host": parsed.netloc, "Connection": "close", "Accept-Encoding": "identity",
            "User-Agent": "telegram-job-applicator/2",
            "Accept": "text/html, text/plain",
        })
        with client.getresponse() as reply:
            fields = {name.lower(): value for name, value in reply.getheaders()}
            if reply.status != 200:
                return HTTPResult(reply.status, fields)
            if fields.get("content-encoding", "").lower() not in {"", "identity"}:
                raise FetchError("unsupported_content", http_status=reply.status)
            media = fields.get("content-type", "").split(";", 1)[0].strip().lower()
            maximum = (settings.max_document_bytes if media in DOCUMENTS
                       else settings.max_response_bytes)
            if reply.length is not None and reply.length > maximum:
                raise FetchError("document_too_large" if media in DOCUMENTS else "response_too_large",
                                 http_status=reply.status)
            body = bytearray()
            while True:
                # getresponse() detaches close-delimited sockets; the file object
                # still owns the descriptor. The deadline timer bounds this read.
                remaining()
                piece = reply.read1(min(65536, maximum + 1 - len(body)))
                if not piece:
                    break
                body.extend(piece)
                if len(body) > maximum:
                    raise FetchError("document_too_large" if media in DOCUMENTS else "response_too_large",
                                     http_status=reply.status)
            remaining()
            if reply.length not in {None, 0}:
                raise FetchError("network_error", http_status=reply.status)
            return HTTPResult(reply.status, fields, bytes(body))
    except TimeoutError:
        raise FetchError("timeout") from None
    except (OSError, ValueError, http.client.HTTPException):
        remaining()
        raise FetchError("network_error") from None
    finally:
        timer.cancel()
        client.close()
        sock.close()


def fetch_description(url):
    if not isinstance(url, str) or len(url) > 2048 or not safe_url(url):
        raise FetchError("invalid_address")
    parts = urlsplit(url)
    if (parts.scheme != "https" or parts.port not in (443, None) or parts.username is not None
            or parts.fragment or not parts.hostname.isascii() or "%" in parts.netloc):
        raise FetchError("unsupported_address")
    reply = _pinned_request(url, {}, deadline(12),
                            SimpleNamespace(max_document_bytes=0, max_response_bytes=256_000))
    mime = reply.headers.get("content-type", "").partition(";")[0].strip().lower()
    if reply.status != 200 or mime not in {"text/html", "text/plain"}:
        raise FetchError("unsupported_response")
    text = reply.body.decode("utf-8", errors="replace")
    if mime == "text/html":
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(text, "html.parser")
        for tag in soup.select("script,style,iframe,nav,footer,template,noscript"):
            tag.decompose()
        text = soup.get_text(" ", strip=True)
    return " ".join(text.split())[:16000]
