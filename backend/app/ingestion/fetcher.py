"""Secure HTTP fetching of RSS/Atom feeds (SSRF-protected, bounded, retrying).

Only the HTTP layer: no parsing, no database, nothing persisted. ``fetch_feed``
returns a structured :class:`FetchResult` and never raises for network problems.

Security model (master specification 4.2, 4.3, 6.3):

- **HTTPS only**, default port only, no credentials in the URL, no IP-literal hosts.
- **Every request is checked**, including each redirect hop: the hostname is
  resolved and *all* addresses must be public (global unicast). The connection
  is then **pinned** to a validated address (TLS still verifies the certificate
  against the original hostname via SNI), so DNS cannot change between the check
  and the connection (no DNS-rebinding window).
- **Redirects are followed manually** (never by httpx), up to a limit, and an
  ``http://`` or otherwise unsafe target ends the fetch. Each followed hop is
  recorded in ``FetchResult.redirect_chain`` (see "Redirect information").
- Environment proxies are never used (an explicit transport is always supplied).
- TLS certificate verification is never disabled.

Bounded memory (no decompression at all): requests send ``Accept-Encoding:
identity`` and any response that still carries a ``Content-Encoding`` other than
``identity`` is rejected *without reading its body*. The body is read as raw bytes
in 64 KiB chunks and abandoned the moment it passes ``max_response_bytes``, so
memory use is at most ``max_response_bytes`` plus one chunk, whatever the server
sends. (Compressing would save bandwidth, but httpx decodes a whole received chunk
before the size can be checked, which a malicious response can exploit.)

Time limit: ``total_timeout`` is a deadline for one attempt, covering DNS
resolution, connecting, waiting for headers, every redirect hop and the download.
It is enforced by

- checking it before every hop and again when the headers arrive,
- giving each request ``min(configured timeout, time remaining)`` for connect,
  read (which is the wait for headers and for each body chunk), write and pool;
  these are recomputed inside the transport after DNS resolution and again before
  every validated-address connection attempt (including fallbacks), and no
  connection is started once the deadline has passed,
- running DNS resolution in a worker thread and abandoning it at the deadline,
- checking it between body chunks.

Unavoidable limitations: ``getaddrinfo`` cannot be cancelled, so an abandoned
lookup keeps its worker thread busy until the OS resolver gives up (the fetch
itself returns on time); and while a body chunk is being awaited the deadline can
be overshot by at most that request's read timeout (``min(read_timeout, time
remaining when the hop started)``). Retries each get a fresh deadline, so the
worst case for a whole call is ``max_attempts`` deadlines plus the backoff waits.

Redirect information: every followed hop is a :class:`RedirectHop`. 301 and 308
are permanent, 302, 303 and 307 temporary. ``FetchResult.permanent_redirect_url``
is where the *requested* URL has permanently moved (the target after the leading
run of permanent hops), for the ingestion service to log for review. The fetcher
never changes a stored feed URL itself.

Retries (``FetchConfig``): transient failures only (timeouts, connection errors,
429 and 5xx), at most ``max_attempts`` with capped exponential backoff, honouring
a capped ``Retry-After``. Other 4xx responses, unsafe URLs, oversized or
compressed responses, TLS errors and redirect problems are final.
"""

import concurrent.futures
import ipaddress
import socket
import ssl
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from enum import StrEnum
from urllib.parse import urljoin, urlsplit

import httpx

from app.core.datetime_utils import utc_now

Resolver = Callable[[str, int], list[str]]

_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
PERMANENT_REDIRECT_STATUSES = frozenset({301, 308})
_VALIDATOR_MAX_LENGTH = 1024
_READ_CHUNK_BYTES = 64 * 1024
_DEADLINE_EXTENSION = "feedmind_deadline"  # request extension read by _SafeTransport
_DNS_WORKERS = 4
_NAT64_PREFIX = ipaddress.ip_network("64:ff9b::/96")


@dataclass(frozen=True, slots=True)
class FetchConfig:
    """Limits and retry policy. All values are validated on construction."""

    connect_timeout: float = 5.0
    read_timeout: float = 30.0
    total_timeout: float = 60.0  # per attempt: DNS, redirects, headers and download
    max_response_bytes: int = 5 * 1024 * 1024  # bytes read from the wire (identity)
    max_redirects: int = 5
    max_attempts: int = 3  # 3 attempts: waits of 1 s and 2 s between them
    backoff_base: float = 1.0
    backoff_factor: float = 2.0
    backoff_max: float = 30.0
    retry_after_max: float = 60.0
    allowed_ports: frozenset[int] = frozenset({443})
    user_agent: str = "FeedMind/0.1 (RSS feed aggregator)"

    def __post_init__(self) -> None:
        positive = (
            "connect_timeout",
            "read_timeout",
            "total_timeout",
            "max_response_bytes",
            "backoff_base",
            "backoff_factor",
            "backoff_max",
            "retry_after_max",
        )
        for name in positive:
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be positive")
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        if self.max_redirects < 0:
            raise ValueError("max_redirects must not be negative")
        if not self.allowed_ports:
            raise ValueError("allowed_ports must not be empty")


DEFAULT_FETCH_CONFIG = FetchConfig()


class FetchOutcome(StrEnum):
    OK = "OK"  # 200 with content
    NOT_MODIFIED = "NOT_MODIFIED"  # 304 to a conditional request: a success
    FAILED = "FAILED"


class FetchErrorCode(StrEnum):
    """Stable, machine-readable failure reasons."""

    UNSAFE_URL = "unsafe_url"
    TOO_MANY_REDIRECTS = "too_many_redirects"
    BAD_REDIRECT = "bad_redirect"
    RESPONSE_TOO_LARGE = "response_too_large"
    TIMEOUT = "timeout"  # retryable (incl. the total time limit)
    CONNECTION_ERROR = "connection_error"  # retryable (incl. DNS failures)
    TLS_ERROR = "tls_error"
    RATE_LIMITED = "rate_limited"  # 429, retryable
    SERVER_ERROR = "server_error"  # 5xx, retryable
    CLIENT_ERROR = "client_error"  # other 4xx
    UNEXPECTED_STATUS = "unexpected_status"
    UNEXPECTED_NOT_MODIFIED = "unexpected_not_modified"
    INVALID_RESPONSE = "invalid_response"  # e.g. an unexpected Content-Encoding


@dataclass(frozen=True, slots=True)
class RedirectHop:
    """One redirect that was followed."""

    status_code: int  # 301, 302, 303, 307 or 308
    from_url: str
    to_url: str  # absolute, already validated

    @property
    def permanent(self) -> bool:
        return self.status_code in PERMANENT_REDIRECT_STATUSES


@dataclass(frozen=True, slots=True)
class FetchResult:
    outcome: FetchOutcome
    url: str  # the URL requested
    final_url: str | None  # after redirects; None if no response was reached
    status_code: int | None
    content: bytes | None  # only for OK
    content_type: str | None
    # Validators to persist for the next conditional request. For NOT_MODIFIED the
    # server's new values if it sent any, otherwise the ones that were sent.
    etag: str | None
    last_modified: str | None
    attempts: int
    # The redirects followed by the final attempt, in order (also on failures).
    redirect_chain: tuple[RedirectHop, ...]
    error_code: FetchErrorCode | None = None
    error_message: str | None = None  # short and safe to store (no URL, no secrets)
    retry_after: float | None = None  # seconds requested by the server (uncapped)

    @property
    def succeeded(self) -> bool:
        return self.outcome is not FetchOutcome.FAILED

    @property
    def redirects(self) -> int:
        """Number of redirects followed."""
        return len(self.redirect_chain)

    @property
    def permanent_redirect_url(self) -> str | None:
        """Where the requested URL has *permanently* moved, if it has.

        Follows the chain from the start while hops are permanent (301/308) and
        returns the last such target, so a chain 301 -> 302 reports the 301's
        target, and 302 -> 301 (a temporary hop first) reports ``None``: the
        requested URL itself did not move permanently. The stored feed URL is
        never changed by the fetcher; the caller decides what to log or review.
        """
        target = None
        for hop in self.redirect_chain:
            if not hop.permanent:
                break
            target = hop.to_url
        return target

    @property
    def permanent_redirect(self) -> bool:
        return self.permanent_redirect_url is not None


class UnsafeUrlError(Exception):
    """The URL (or a redirect target) must not be fetched."""


# --- URL and address validation -------------------------------------------------------


def is_public_address(address: str) -> bool:
    """True only for a globally routable address.

    Rejects private, loopback, link-local, shared (CGNAT), multicast, reserved and
    documentation ranges, and IPv6 forms that embed an IPv4 address (IPv4-mapped,
    6to4, Teredo, NAT64) unless the embedded address is public too.
    """
    try:
        ip = ipaddress.ip_address(address.partition("%")[0])
    except ValueError:
        return False
    return _is_public(ip)


def _is_public(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    # ``is_global`` alone is not enough: multicast addresses (224.0.0.0/4, ff00::/8)
    # report is_global=True, so the other classes are excluded explicitly.
    if (
        not ip.is_global
        or ip.is_multicast
        or ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_unspecified
        or ip.is_reserved
    ):
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        embedded: list[ipaddress.IPv4Address | None] = [ip.ipv4_mapped, ip.sixtofour]
        if ip.teredo is not None:
            embedded.extend(ip.teredo)
        if ip in _NAT64_PREFIX:
            embedded.append(ipaddress.IPv4Address(ip.packed[-4:]))
        return all(e is None or _is_public(e) for e in embedded)
    return True


def check_feed_url(url: str, config: FetchConfig) -> None:
    """Static checks (no DNS): raise UnsafeUrlError if the URL must not be fetched."""
    if (
        not isinstance(url, str)
        or not url
        or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in url)
    ):
        raise UnsafeUrlError("URL is empty or contains whitespace/control characters")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise UnsafeUrlError("URL is malformed") from None
    if parts.scheme.lower() != "https":
        raise UnsafeUrlError("only https URLs are allowed")
    host = parts.hostname
    if not host:
        raise UnsafeUrlError("URL has no host")
    if parts.username is not None or parts.password is not None:
        raise UnsafeUrlError("URLs with credentials are not allowed")
    if (port if port is not None else 443) not in config.allowed_ports:
        raise UnsafeUrlError("port is not allowed")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return  # a hostname, as required
    raise UnsafeUrlError("IP-address hosts are not allowed")


def system_resolver(host: str, port: int) -> list[str]:
    """Resolve ``host`` with the system resolver (the production default)."""
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


def _limit_timeouts(timeouts: object, remaining: float) -> dict[str, float | None]:
    """The request's connect/read/write/pool timeouts, none above ``remaining``."""
    current = timeouts if isinstance(timeouts, dict) else {}
    return {
        phase: remaining
        if current.get(phase) is None
        else min(current[phase], remaining)
        for phase in ("connect", "read", "write", "pool")
    }


class _SafeTransport(httpx.BaseTransport):
    """Validates every request's destination and pins the connection to it."""

    def __init__(
        self,
        inner: httpx.BaseTransport,
        resolver: Resolver,
        config: FetchConfig,
        monotonic: Callable[[], float],
    ) -> None:
        self._inner = inner
        self._resolver = resolver
        self._config = config
        self._monotonic = monotonic
        # DNS runs in worker threads so a slow lookup can be abandoned at the
        # deadline (getaddrinfo itself cannot be cancelled).
        self._dns = concurrent.futures.ThreadPoolExecutor(
            max_workers=_DNS_WORKERS, thread_name_prefix="feed-dns"
        )

    def _resolve(self, host: str, port: int, deadline: float | None) -> list[str]:
        if deadline is None:
            return self._resolver(host, port)
        remaining = deadline - self._monotonic()
        if remaining <= 0:
            raise httpx.ConnectTimeout("time limit reached before DNS resolution")
        future = self._dns.submit(self._resolver, host, port)
        try:
            raw = future.result(timeout=remaining)
        except concurrent.futures.TimeoutError:
            future.cancel()
            raise httpx.ConnectTimeout("DNS resolution timed out") from None
        if self._monotonic() > deadline:
            raise httpx.ConnectTimeout("DNS resolution exceeded the time limit")
        return raw

    def _public_addresses(
        self, host: str, port: int, deadline: float | None
    ) -> list[str]:
        try:
            raw = self._resolve(host, port, deadline)
        except OSError:
            raise httpx.ConnectError("DNS resolution failed") from None
        addresses = list(dict.fromkeys(a.partition("%")[0] for a in raw))
        if not addresses:
            raise httpx.ConnectError("DNS resolution returned no addresses")
        if not all(is_public_address(address) for address in addresses):
            raise UnsafeUrlError("host resolves to a non-public address")
        return addresses

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        check_feed_url(str(request.url), self._config)  # defence in depth
        deadline = request.extensions.get(_DEADLINE_EXTENSION)
        host = request.url.raw_host.decode("ascii")
        addresses = self._public_addresses(host, request.url.port or 443, deadline)
        extensions = {
            key: value
            for key, value in request.extensions.items()
            if key != _DEADLINE_EXTENSION
        }
        last_error: httpx.ConnectError | httpx.ConnectTimeout | None = None
        for address in addresses:
            # The timeouts on the request were computed before DNS ran (and before
            # any earlier address failed). Recompute them from the time that is
            # *now* left, and never start a connection once the deadline is spent.
            attempt_extensions = dict(extensions)
            if deadline is not None:
                remaining = deadline - self._monotonic()
                if remaining <= 0:
                    raise httpx.ConnectTimeout("time limit reached before connecting")
                attempt_extensions["timeout"] = _limit_timeouts(
                    attempt_extensions.get("timeout"), remaining
                )
            pinned = httpx.Request(
                method=request.method,
                url=request.url.copy_with(host=address),
                headers=request.headers,  # keeps the original Host header
                extensions={**attempt_extensions, "sni_hostname": host},
            )
            try:
                return self._inner.handle_request(pinned)
            except (httpx.ConnectError, httpx.ConnectTimeout) as error:
                if _is_tls_error(error):
                    raise
                last_error = error  # try the next validated address
        assert last_error is not None
        raise last_error

    def close(self) -> None:
        self._dns.shutdown(wait=False, cancel_futures=True)
        self._inner.close()


# --- Header helpers ------------------------------------------------------------------


def _validator(value: str | None) -> str | None:
    """A conditional-request validator that is safe to send and store, or None."""
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned or len(cleaned) > _VALIDATOR_MAX_LENGTH:
        return None
    if any(not 32 <= ord(ch) <= 126 for ch in cleaned):
        return None  # control characters (header injection) or non-ASCII
    return cleaned


def parse_retry_after(value: str | None, now: datetime) -> float | None:
    """Seconds from a ``Retry-After`` header (delay or HTTP-date), else None."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if text.isascii() and text.isdigit() and len(text) <= 12:
        return float(int(text))
    try:
        moment = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return max(0.0, (moment - now).total_seconds())


def _retry_delay(config: FetchConfig, attempt: int, retry_after: float | None) -> float:
    backoff = min(
        config.backoff_base * config.backoff_factor ** (attempt - 1), config.backoff_max
    )
    if retry_after is None:
        return backoff
    return max(backoff, min(retry_after, config.retry_after_max))


def _is_tls_error(error: BaseException) -> bool:
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        if isinstance(current, ssl.SSLError):
            return True
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return False


def _has_content_encoding(response: httpx.Response) -> bool:
    """True if the response declares a compression other than ``identity``."""
    value = response.headers.get("content-encoding", "")
    return any(
        token.strip().lower() not in ("", "identity") for token in value.split(",")
    )


# --- Fetching --------------------------------------------------------------------------


class _DeadlineExceeded(Exception):
    pass


@dataclass(frozen=True, slots=True)
class _Attempt:
    result: FetchResult
    retryable: bool


def _failure(
    url: str,
    code: FetchErrorCode,
    message: str,
    *,
    retryable: bool,
    final_url: str | None = None,
    status_code: int | None = None,
    chain: tuple[RedirectHop, ...] = (),
    retry_after: float | None = None,
) -> _Attempt:
    return _Attempt(
        FetchResult(
            outcome=FetchOutcome.FAILED,
            url=url,
            final_url=final_url,
            status_code=status_code,
            content=None,
            content_type=None,
            etag=None,
            last_modified=None,
            attempts=0,
            redirect_chain=chain,
            error_code=code,
            error_message=message,
            retry_after=retry_after,
        ),
        retryable,
    )


def _hop_timeout(config: FetchConfig, remaining: float) -> httpx.Timeout:
    """Per-request timeouts, never longer than the time left for this attempt."""
    return httpx.Timeout(
        connect=min(config.connect_timeout, remaining),
        read=min(config.read_timeout, remaining),
        write=min(config.connect_timeout, remaining),
        pool=min(config.connect_timeout, remaining),
    )


def _attempt(
    client: httpx.Client,
    url: str,
    request_headers: dict[str, str],
    config: FetchConfig,
    monotonic: Callable[[], float],
    now: Callable[[], datetime],
) -> _Attempt:
    """One pass through the (manually followed) redirect chain, within one deadline."""
    deadline = monotonic() + config.total_timeout
    current = url
    chain: list[RedirectHop] = []

    def fail(
        code: FetchErrorCode,
        message: str,
        *,
        retryable: bool,
        status_code: int | None = None,
    ) -> _Attempt:
        return _failure(
            url,
            code,
            message,
            retryable=retryable,
            final_url=current,
            status_code=status_code,
            chain=tuple(chain),
        )

    for _hop in range(config.max_redirects + 1):
        try:
            check_feed_url(current, config)
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise _DeadlineExceeded
            with client.stream(
                "GET",
                current,
                headers=request_headers,
                timeout=_hop_timeout(config, remaining),
                extensions={_DEADLINE_EXTENSION: deadline},
            ) as response:
                if monotonic() > deadline:  # the headers arrived after the deadline
                    raise _DeadlineExceeded
                status = response.status_code
                if status in _REDIRECT_STATUSES:
                    if len(chain) == config.max_redirects:
                        return fail(
                            FetchErrorCode.TOO_MANY_REDIRECTS,
                            f"more than {config.max_redirects} redirects",
                            retryable=False,
                            status_code=status,
                        )
                    location = response.headers.get("location", "").strip()
                    if not location:
                        return fail(
                            FetchErrorCode.BAD_REDIRECT,
                            "redirect without a Location header",
                            retryable=False,
                            status_code=status,
                        )
                    target = urljoin(current, location)
                    check_feed_url(target, config)  # unsafe: never recorded or followed
                    chain.append(RedirectHop(status, current, target))
                    current = target
                    continue
                return _final_response(
                    response, url, current, request_headers, config, tuple(chain),
                    deadline, monotonic, now,
                )  # fmt: skip
        except UnsafeUrlError as error:
            return fail(FetchErrorCode.UNSAFE_URL, str(error), retryable=False)
        except _DeadlineExceeded:
            return fail(
                FetchErrorCode.TIMEOUT, "total time limit exceeded", retryable=True
            )
        except httpx.TimeoutException:
            return fail(FetchErrorCode.TIMEOUT, "request timed out", retryable=True)
        except httpx.DecodingError:
            return fail(
                FetchErrorCode.INVALID_RESPONSE,
                "response could not be decoded",
                retryable=False,
            )
        except httpx.TransportError as error:
            if _is_tls_error(error):
                return fail(FetchErrorCode.TLS_ERROR, "TLS error", retryable=False)
            return fail(
                FetchErrorCode.CONNECTION_ERROR, "connection error", retryable=True
            )
        except httpx.InvalidURL:
            return fail(FetchErrorCode.UNSAFE_URL, "URL is invalid", retryable=False)
    raise AssertionError("unreachable: the loop always returns")  # pragma: no cover


def _final_response(
    response: httpx.Response,
    url: str,
    final_url: str,
    request_headers: dict[str, str],
    config: FetchConfig,
    chain: tuple[RedirectHop, ...],
    deadline: float,
    monotonic: Callable[[], float],
    now: Callable[[], datetime],
) -> _Attempt:
    status = response.status_code

    def fail(
        code: FetchErrorCode,
        message: str,
        *,
        retryable: bool,
        retry_after: float | None = None,
    ) -> _Attempt:
        return _failure(
            url,
            code,
            message,
            retryable=retryable,
            final_url=final_url,
            status_code=status,
            chain=chain,
            retry_after=retry_after,
        )

    if status == 304:
        sent_etag = request_headers.get("If-None-Match")
        sent_modified = request_headers.get("If-Modified-Since")
        if sent_etag is None and sent_modified is None:
            return fail(
                FetchErrorCode.UNEXPECTED_NOT_MODIFIED,
                "304 received for an unconditional request",
                retryable=False,
            )
        return _Attempt(
            FetchResult(
                outcome=FetchOutcome.NOT_MODIFIED,
                url=url,
                final_url=final_url,
                status_code=status,
                content=None,
                content_type=None,
                etag=_validator(response.headers.get("etag")) or sent_etag,
                last_modified=_validator(response.headers.get("last-modified"))
                or sent_modified,
                attempts=0,
                redirect_chain=chain,
            ),
            False,
        )

    if status == 200:
        if _has_content_encoding(response):
            # We asked for identity. Never decode: a compressed body could expand
            # far beyond the limit inside a single chunk. The body is not read.
            return fail(
                FetchErrorCode.INVALID_RESPONSE,
                "unexpected Content-Encoding (identity was requested)",
                retryable=False,
            )
        declared = response.headers.get("content-length", "").strip()
        if declared.isdigit() and int(declared) > config.max_response_bytes:
            return fail(
                FetchErrorCode.RESPONSE_TOO_LARGE,
                f"response exceeds {config.max_response_bytes} bytes",
                retryable=False,
            )
        chunks: list[bytes] = []
        size = 0
        # Raw (undecoded) bytes, in bounded chunks, abandoned once over the limit.
        for chunk in response.iter_raw(chunk_size=_READ_CHUNK_BYTES):
            size += len(chunk)
            if size > config.max_response_bytes:
                return fail(
                    FetchErrorCode.RESPONSE_TOO_LARGE,
                    f"response exceeds {config.max_response_bytes} bytes",
                    retryable=False,
                )
            if monotonic() > deadline:
                raise _DeadlineExceeded
            chunks.append(chunk)
        return _Attempt(
            FetchResult(
                outcome=FetchOutcome.OK,
                url=url,
                final_url=final_url,
                status_code=status,
                content=b"".join(chunks),
                content_type=response.headers.get("content-type"),
                etag=_validator(response.headers.get("etag")),
                last_modified=_validator(response.headers.get("last-modified")),
                attempts=0,
                redirect_chain=chain,
            ),
            False,
        )

    retry_after = parse_retry_after(response.headers.get("retry-after"), now())
    if status == 429:
        return fail(
            FetchErrorCode.RATE_LIMITED,
            "HTTP 429 Too Many Requests",
            retryable=True,
            retry_after=retry_after,
        )
    if 500 <= status <= 599:
        return fail(
            FetchErrorCode.SERVER_ERROR,
            f"HTTP {status}",
            retryable=True,
            retry_after=retry_after,
        )
    if 400 <= status <= 499:
        return fail(FetchErrorCode.CLIENT_ERROR, f"HTTP {status}", retryable=False)
    return fail(
        FetchErrorCode.UNEXPECTED_STATUS,
        f"unexpected HTTP status {status}",
        retryable=False,
    )


def fetch_feed(
    url: str,
    *,
    etag: str | None = None,
    last_modified: str | None = None,
    config: FetchConfig = DEFAULT_FETCH_CONFIG,
    transport: httpx.BaseTransport | None = None,
    resolver: Resolver | None = None,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
    now: Callable[[], datetime] = utc_now,
) -> FetchResult:
    """Fetch a feed, retrying transient failures; never raises for network errors.

    ``etag`` / ``last_modified`` are the validators stored from the previous fetch;
    when given they are sent as ``If-None-Match`` / ``If-Modified-Since`` and a 304
    answer is reported as ``NOT_MODIFIED``. The returned result carries the
    validators to store next time, and the redirects that were followed.

    ``transport`` (the *inner* transport, default a real ``httpx.HTTPTransport``),
    ``resolver``, ``sleep``, ``monotonic`` and ``now`` exist for deterministic
    tests; the SSRF checks and address pinning always apply on top of them.
    """
    request_headers = {
        "User-Agent": config.user_agent,
        "Accept": (
            "application/rss+xml, application/atom+xml, application/xml;q=0.9, "
            "text/xml;q=0.8, */*;q=0.5"
        ),
        # No compression: responses are never decoded (see the module docstring).
        "Accept-Encoding": "identity",
    }
    if (sent_etag := _validator(etag)) is not None:
        request_headers["If-None-Match"] = sent_etag
    if (sent_modified := _validator(last_modified)) is not None:
        request_headers["If-Modified-Since"] = sent_modified

    inner = transport if transport is not None else httpx.HTTPTransport(retries=0)
    safe = _SafeTransport(inner, resolver or system_resolver, config, monotonic)
    timeout = httpx.Timeout(
        connect=config.connect_timeout,
        read=config.read_timeout,
        write=config.connect_timeout,
        pool=config.connect_timeout,
    )
    with httpx.Client(
        transport=safe, follow_redirects=False, timeout=timeout
    ) as client:
        for attempt_number in range(1, config.max_attempts + 1):
            attempt = _attempt(client, url, request_headers, config, monotonic, now)
            result = replace(attempt.result, attempts=attempt_number)
            if not attempt.retryable or attempt_number == config.max_attempts:
                return result
            sleep(_retry_delay(config, attempt_number, result.retry_after))
    raise AssertionError("unreachable: max_attempts >= 1")  # pragma: no cover
