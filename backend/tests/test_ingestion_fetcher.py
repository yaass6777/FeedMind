"""Unit tests for the secure feed fetcher.

Fully offline and deterministic: HTTP is served by ``httpx.MockTransport`` (as the
*inner* transport, beneath the fetcher's SSRF/pinning layer), DNS by an injected
resolver, and time by injected ``sleep``/``monotonic``/``now`` functions. An
autouse fixture makes any real DNS lookup fail the test.
"""

import ast
import gzip
import socket
import ssl
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from app.ingestion import fetcher
from app.ingestion.fetcher import (
    FetchConfig,
    FetchErrorCode,
    FetchOutcome,
    FetchResult,
    RedirectHop,
    check_feed_url,
    fetch_feed,
    is_public_address,
    parse_retry_after,
)

FEED_URL = "https://feeds.example.com/rss.xml"
PUBLIC_IP = "93.184.216.34"
PUBLIC_IPV6 = "2606:2800:220:1:248:1893:25c8:1946"
NOW = datetime(2026, 11, 23, 12, 0, 0, tzinfo=UTC)
RSS = (
    b'<?xml version="1.0"?><rss version="2.0"><channel><title>T</title></channel></rss>'
)


def FIXED_NOW() -> datetime:
    return NOW


@pytest.fixture(autouse=True)
def no_real_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("a test attempted a real DNS lookup")

    monkeypatch.setattr(socket, "getaddrinfo", forbidden)


@dataclass
class Run:
    result: FetchResult
    requests: list[httpx.Request] = field(default_factory=list)
    sleeps: list[float] = field(default_factory=list)
    resolutions: list[tuple[str, int]] = field(default_factory=list)

    def hosts(self) -> list[str]:
        """The hostname each request was *for* (its Host header)."""
        return [request.headers["host"] for request in self.requests]

    def paths(self) -> list[str]:
        return [request.url.raw_path.decode() for request in self.requests]


Handler = Callable[[httpx.Request], httpx.Response]


def run(
    handler: Handler,
    url: str = FEED_URL,
    *,
    addresses: dict[str, list[str]] | list[str] | None = None,
    config: FetchConfig | None = None,
    on_resolve: Callable[[str, int], None] | None = None,
    **kwargs: object,
) -> Run:
    """Run fetch_feed against ``handler``; every host resolves to PUBLIC_IP by default.

    ``on_resolve`` runs inside every DNS lookup (to simulate a slow resolver).
    """
    outcome = Run(result=None)  # type: ignore[arg-type]

    def recording(request: httpx.Request) -> httpx.Response:
        outcome.requests.append(request)
        return handler(request)

    def resolver(host: str, port: int) -> list[str]:
        outcome.resolutions.append((host, port))
        if on_resolve is not None:
            on_resolve(host, port)
        if isinstance(addresses, dict):
            return addresses[host]
        return addresses if addresses is not None else [PUBLIC_IP]

    outcome.result = fetch_feed(
        url,
        config=config or FetchConfig(),
        transport=httpx.MockTransport(recording),
        resolver=resolver,
        sleep=outcome.sleeps.append,
        now=FIXED_NOW,
        **kwargs,  # type: ignore[arg-type]
    )
    return outcome


def body_response(body: bytes, status: int = 200, **headers: str) -> httpx.Response:
    """A response whose body is *streamed* (not pre-read), like a real one.

    ``httpx.Response(content=...)`` reads its body at construction, after which the
    fetcher's raw streaming would raise StreamConsumed.
    """
    return httpx.Response(
        status,
        headers={"Content-Length": str(len(body)), **headers},
        stream=httpx.ByteStream(body),
    )


def feed_response(**headers: str) -> httpx.Response:
    return body_response(RSS, **headers)


class UnreadableStream(httpx.SyncByteStream):
    """A body that fails the test if anything tries to read it."""

    def __iter__(self) -> Iterator[bytes]:
        raise AssertionError("the response body must not be read")
        yield b""  # pragma: no cover


def encoded_response(encoding: str, *, content_length: str = "2048") -> httpx.Response:
    """A 200 declaring ``Content-Encoding`` whose body must never be touched."""
    return httpx.Response(
        200,
        headers={"Content-Encoding": encoding, "Content-Length": content_length},
        stream=UnreadableStream(),
    )


class Clock:
    """A fake monotonic clock, advanced explicitly by the test."""

    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def sequence(*steps: httpx.Response | Exception) -> Handler:
    """A handler answering the n-th request with the n-th step (raising exceptions)."""
    remaining = list(steps)

    def handler(request: httpx.Request) -> httpx.Response:
        step = remaining.pop(0)
        if isinstance(step, Exception):
            raise step
        return step

    return handler


def routes(table: dict[str, Callable[[], httpx.Response]]) -> Handler:
    """Answer by ``host + path``; unknown routes fail the test."""

    def handler(request: httpx.Request) -> httpx.Response:
        key = request.headers["host"] + request.url.raw_path.decode()
        assert key in table, f"unexpected request to {key}"
        return table[key]()

    return handler


def redirect(location: str, status: int = 301) -> Callable[[], httpx.Response]:
    return lambda: httpx.Response(status, headers={"Location": location})


# --- Success -----------------------------------------------------------------------------


def test_successful_fetch_returns_content_and_validators() -> None:
    response = feed_response(
        **{
            "Content-Type": "application/rss+xml; charset=utf-8",
            "ETag": '"abc123"',
            "Last-Modified": "Mon, 23 Nov 2026 10:00:00 GMT",
        }
    )

    outcome = run(sequence(response))

    result = outcome.result
    assert result.outcome is FetchOutcome.OK
    assert result.succeeded is True
    assert (result.status_code, result.content) == (200, RSS)
    assert result.content_type == "application/rss+xml; charset=utf-8"
    assert result.etag == '"abc123"'
    assert result.last_modified == "Mon, 23 Nov 2026 10:00:00 GMT"
    assert (result.url, result.final_url) == (FEED_URL, FEED_URL)
    assert (result.attempts, result.redirects) == (1, 0)
    assert (result.error_code, result.error_message, result.retry_after) == (
        None,
        None,
        None,
    )
    assert outcome.sleeps == []


def test_response_without_validators_gives_none() -> None:
    result = run(sequence(feed_response())).result

    assert (result.etag, result.last_modified) == (None, None)


@pytest.mark.parametrize(
    "bad", ["", "   ", "bad\x00value", "line\r\nbreak", "café", "x" * 2000, None, 42]
)
def test_unusable_validators_are_dropped(bad: object) -> None:
    assert fetcher._validator(bad) is None  # type: ignore[arg-type]


@pytest.mark.parametrize("good", ['"abc"', 'W/"abc"', '  "abc"  ', "x" * 1024])
def test_usable_validators_are_kept_trimmed(good: str) -> None:
    assert fetcher._validator(good) == good.strip()


def test_oversized_response_validator_is_dropped_from_the_result() -> None:
    result = run(sequence(feed_response(ETag="x" * 2000))).result

    assert result.outcome is FetchOutcome.OK
    assert result.etag is None


def test_request_headers_and_no_conditional_headers_by_default() -> None:
    outcome = run(sequence(feed_response()))

    (request,) = outcome.requests
    assert request.method == "GET"
    assert request.headers["user-agent"] == "FeedMind/0.1 (RSS feed aggregator)"
    assert "rss" in request.headers["accept"]
    assert request.headers["accept-encoding"] == "identity"
    assert "if-none-match" not in request.headers
    assert "if-modified-since" not in request.headers
    assert "authorization" not in request.headers and "cookie" not in request.headers


def test_connection_is_pinned_to_the_validated_address() -> None:
    outcome = run(sequence(feed_response()))

    (request,) = outcome.requests
    assert request.url.host == PUBLIC_IP  # connects to the validated IP...
    assert request.headers["host"] == "feeds.example.com"  # ...for this host
    assert request.extensions["sni_hostname"] == "feeds.example.com"  # TLS name
    assert outcome.resolutions == [("feeds.example.com", 443)]


def test_ipv6_address_is_pinned_too() -> None:
    outcome = run(sequence(feed_response()), addresses=[PUBLIC_IPV6])

    (request,) = outcome.requests
    assert request.url.host == PUBLIC_IPV6
    assert outcome.result.outcome is FetchOutcome.OK


def test_path_and_query_are_sent_unchanged() -> None:
    url = "https://feeds.example.com/a/b.xml?q=site:x.com&hl=en-IN&oc=5"

    outcome = run(sequence(feed_response()), url)

    assert outcome.paths() == ["/a/b.xml?q=site:x.com&hl=en-IN&oc=5"]


def test_falls_back_to_the_next_validated_address_on_connect_failure() -> None:
    outcome = run(
        sequence(httpx.ConnectError("refused"), feed_response()),
        addresses=[PUBLIC_IPV6, PUBLIC_IP],
    )

    assert [r.url.host for r in outcome.requests] == [PUBLIC_IPV6, PUBLIC_IP]
    assert outcome.result.outcome is FetchOutcome.OK
    assert outcome.result.attempts == 1


def test_default_inner_transport_is_a_plain_verifying_transport(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: list[dict[str, object]] = []

    def fake_transport(**kwargs: object) -> httpx.MockTransport:
        created.append(kwargs)
        return httpx.MockTransport(lambda request: feed_response())

    monkeypatch.setattr(fetcher.httpx, "HTTPTransport", fake_transport)

    result = fetch_feed(FEED_URL, resolver=lambda host, port: [PUBLIC_IP])

    assert result.outcome is FetchOutcome.OK
    assert created == [{"retries": 0}]  # no verify=False, no proxies, no retries


def test_system_resolver_collects_addresses(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_getaddrinfo(host: str, port: int, type: int = 0) -> list[tuple]:
        assert (host, port, type) == ("feeds.example.com", 443, socket.SOCK_STREAM)
        return [
            (socket.AF_INET, type, 6, "", (PUBLIC_IP, 443)),
            (socket.AF_INET6, type, 6, "", (PUBLIC_IPV6, 443, 0, 0)),
        ]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)

    assert fetcher.system_resolver("feeds.example.com", 443) == [PUBLIC_IP, PUBLIC_IPV6]


# --- Conditional requests and 304 -------------------------------------------------------------


def test_validators_are_sent_as_conditional_headers() -> None:
    outcome = run(
        sequence(feed_response()),
        etag='W/"v1"',
        last_modified="Sun, 22 Nov 2026 08:00:00 GMT",
    )

    (request,) = outcome.requests
    assert request.headers["if-none-match"] == 'W/"v1"'
    assert request.headers["if-modified-since"] == "Sun, 22 Nov 2026 08:00:00 GMT"


def test_only_the_supplied_validator_is_sent() -> None:
    only_etag = run(sequence(feed_response()), etag='"e"').requests[0]
    only_date = run(
        sequence(feed_response()), last_modified="Sun, 22 Nov 2026 08:00:00 GMT"
    ).requests[0]

    assert "if-modified-since" not in only_etag.headers
    assert "if-none-match" not in only_date.headers


@pytest.mark.parametrize(
    "bad", ["", "  ", '"a"\r\nX-Injected: 1', "café", "x" * 2000, None]
)
def test_unsafe_validators_are_never_sent(bad: str | None) -> None:
    outcome = run(sequence(feed_response()), etag=bad, last_modified=bad)

    (request,) = outcome.requests
    assert "if-none-match" not in request.headers
    assert "if-modified-since" not in request.headers
    assert "x-injected" not in request.headers


def test_304_is_a_successful_not_modified_result() -> None:
    outcome = run(
        sequence(httpx.Response(304)),
        etag='"v1"',
        last_modified="Sun, 22 Nov 2026 08:00:00 GMT",
    )

    result = outcome.result
    assert result.outcome is FetchOutcome.NOT_MODIFIED
    assert result.succeeded is True
    assert result.status_code == 304
    assert result.content is None
    assert (result.error_code, result.error_message) == (None, None)
    assert result.attempts == 1
    # No new validators from the server: the ones that were sent are kept.
    assert (result.etag, result.last_modified) == (
        '"v1"',
        "Sun, 22 Nov 2026 08:00:00 GMT",
    )
    assert outcome.sleeps == []


def test_304_with_new_validators_exposes_them() -> None:
    response = httpx.Response(
        304, headers={"ETag": '"v2"', "Last-Modified": "Mon, 23 Nov 2026 09:00:00 GMT"}
    )

    result = run(
        sequence(response), etag='"v1"', last_modified="Sun, 22 Nov 2026 08:00:00 GMT"
    ).result

    assert (result.etag, result.last_modified) == (
        '"v2"',
        "Mon, 23 Nov 2026 09:00:00 GMT",
    )


def test_304_to_an_unconditional_request_is_an_error() -> None:
    result = run(sequence(httpx.Response(304))).result

    assert result.outcome is FetchOutcome.FAILED
    assert result.error_code is FetchErrorCode.UNEXPECTED_NOT_MODIFIED
    assert result.attempts == 1  # not retried


def test_200_with_changed_validators_replaces_the_old_ones() -> None:
    result = run(sequence(feed_response(ETag='"new"')), etag='"old"').result

    assert result.outcome is FetchOutcome.OK
    assert result.etag == '"new"'


# --- Redirects ------------------------------------------------------------------------------------


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_redirects_are_followed(status: int) -> None:
    outcome = run(
        routes(
            {
                "feeds.example.com/rss.xml": redirect(
                    "https://feeds.example.com/new.xml", status
                ),
                "feeds.example.com/new.xml": feed_response,
            }
        )
    )

    result = outcome.result
    assert result.outcome is FetchOutcome.OK
    assert (result.url, result.final_url) == (
        FEED_URL,
        "https://feeds.example.com/new.xml",
    )
    assert result.redirects == 1
    assert outcome.paths() == ["/rss.xml", "/new.xml"]


def test_relative_redirect_locations_are_resolved() -> None:
    outcome = run(
        routes(
            {
                "feeds.example.com/rss.xml": redirect("/moved/feed.xml"),
                "feeds.example.com/moved/feed.xml": feed_response,
            }
        )
    )

    assert outcome.result.final_url == "https://feeds.example.com/moved/feed.xml"


def test_redirect_to_another_public_host_is_validated_and_pinned() -> None:
    outcome = run(
        routes(
            {
                "feeds.example.com/rss.xml": redirect("https://cdn.other.net/feed.xml"),
                "cdn.other.net/feed.xml": feed_response,
            }
        ),
        addresses={"feeds.example.com": [PUBLIC_IP], "cdn.other.net": ["151.101.1.69"]},
    )

    assert outcome.result.outcome is FetchOutcome.OK
    assert outcome.resolutions == [("feeds.example.com", 443), ("cdn.other.net", 443)]
    assert [r.url.host for r in outcome.requests] == [PUBLIC_IP, "151.101.1.69"]


def test_redirect_chain_of_several_hops() -> None:
    outcome = run(
        routes(
            {
                "feeds.example.com/rss.xml": redirect("/a"),
                "feeds.example.com/a": redirect("/b", 302),
                "feeds.example.com/b": redirect("/c", 307),
                "feeds.example.com/c": feed_response,
            }
        )
    )

    assert (outcome.result.outcome, outcome.result.redirects) == (FetchOutcome.OK, 3)


@pytest.mark.parametrize(
    "target",
    [
        "http://feeds.example.com/downgrade.xml",  # https -> http
        "ftp://feeds.example.com/feed.xml",
        "https://user:pw@feeds.example.com/feed.xml",
        "https://93.184.216.34/feed.xml",  # IP literal
        "https://[2606:2800:220:1::1]/feed.xml",
        "https://feeds.example.com:8443/feed.xml",  # not an allowed port
        "https://feeds.example.com/with space.xml",
        "javascript:alert(1)",
        "file:///etc/passwd",
    ],
)
def test_unsafe_redirect_targets_end_the_fetch(target: str) -> None:
    outcome = run(routes({"feeds.example.com/rss.xml": redirect(target)}))

    result = outcome.result
    assert result.outcome is FetchOutcome.FAILED
    assert result.error_code is FetchErrorCode.UNSAFE_URL
    assert result.attempts == 1  # never retried
    assert len(outcome.requests) == 1  # the unsafe target was never requested
    assert outcome.sleeps == []


def test_redirect_to_a_host_resolving_to_a_private_address_is_blocked() -> None:
    outcome = run(
        routes(
            {"feeds.example.com/rss.xml": redirect("https://internal.example.net/")}
        ),
        addresses={
            "feeds.example.com": [PUBLIC_IP],
            "internal.example.net": ["10.0.0.5"],
        },
    )

    assert outcome.result.error_code is FetchErrorCode.UNSAFE_URL
    assert outcome.hosts() == ["feeds.example.com"]  # nothing sent to the private host


def test_redirect_limit_is_enforced() -> None:
    counter = iter(range(1000))
    outcome = run(
        lambda request: httpx.Response(
            302, headers={"Location": f"/hop{next(counter)}"}
        )
    )

    result = outcome.result
    assert result.error_code is FetchErrorCode.TOO_MANY_REDIRECTS
    assert len(outcome.requests) == 6  # the original request + 5 redirects
    assert result.redirects == 5
    assert result.attempts == 1  # a redirect loop is not retried


def test_exactly_the_maximum_number_of_redirects_is_allowed() -> None:
    steps = [httpx.Response(302, headers={"Location": f"/h{n}"}) for n in range(5)]

    outcome = run(sequence(*steps, feed_response()))

    assert (outcome.result.outcome, outcome.result.redirects) == (FetchOutcome.OK, 5)


def test_custom_redirect_limit() -> None:
    steps = [httpx.Response(302, headers={"Location": "/next"}) for _ in range(3)]

    outcome = run(sequence(*steps), config=FetchConfig(max_redirects=2))

    assert outcome.result.error_code is FetchErrorCode.TOO_MANY_REDIRECTS
    assert len(outcome.requests) == 3


def test_zero_redirects_allowed_rejects_any_redirect() -> None:
    result = run(
        sequence(httpx.Response(301, headers={"Location": "/x"})),
        config=FetchConfig(max_redirects=0),
    ).result

    assert result.error_code is FetchErrorCode.TOO_MANY_REDIRECTS


@pytest.mark.parametrize("headers", [{}, {"Location": ""}, {"Location": "   "}])
def test_redirect_without_a_location_is_an_error(headers: dict[str, str]) -> None:
    result = run(sequence(httpx.Response(302, headers=headers))).result

    assert result.error_code is FetchErrorCode.BAD_REDIRECT
    assert result.attempts == 1


# --- Unsafe URLs and addresses ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "http://feeds.example.com/rss.xml",
        "ftp://feeds.example.com/rss.xml",
        "file:///etc/passwd",
        "gopher://feeds.example.com/",
        "//feeds.example.com/rss.xml",
        "feeds.example.com/rss.xml",
        "https://",
        "https:///path",
        "https://user:secret@feeds.example.com/rss.xml",
        "https://user@feeds.example.com/rss.xml",
        "https://feeds.example.com:8443/rss.xml",
        "https://feeds.example.com:80/rss.xml",
        "https://feeds.example.com:abc/rss.xml",
        "https://93.184.216.34/rss.xml",
        "https://127.0.0.1/rss.xml",
        "https://[::1]/rss.xml",
        "https://[2606:2800:220:1::1]/rss.xml",
        "https://feeds.example.com/a b",
        "https://feeds.example.com/\x00",
        "https://feeds.example.com/\r\nHost: evil",
        "",
        "   ",
    ],
)
def test_unsafe_feed_urls_are_rejected_before_any_dns_or_request(url: str) -> None:
    outcome = run(lambda request: pytest.fail("a request was sent"), url)

    result = outcome.result
    assert result.outcome is FetchOutcome.FAILED
    assert result.error_code is FetchErrorCode.UNSAFE_URL
    assert (result.attempts, result.status_code, result.content) == (1, None, None)
    assert outcome.requests == [] and outcome.resolutions == []
    assert outcome.sleeps == []


def test_check_feed_url_accepts_a_normal_https_url() -> None:
    check_feed_url("https://feeds.example.com/rss.xml?a=b", FetchConfig())
    check_feed_url("https://feeds.example.com:443/rss.xml", FetchConfig())


def test_additional_ports_can_be_allowed_by_configuration() -> None:
    config = FetchConfig(allowed_ports=frozenset({443, 8443}))

    check_feed_url("https://feeds.example.com:8443/rss.xml", config)
    with pytest.raises(fetcher.UnsafeUrlError):
        check_feed_url("https://feeds.example.com:9443/rss.xml", config)


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",  # loopback
        "127.255.255.254",
        "10.0.0.1",  # private
        "10.255.255.255",
        "172.16.0.1",
        "172.31.255.255",
        "192.168.1.1",
        "169.254.169.254",  # link-local / cloud metadata
        "169.254.0.1",
        "100.64.0.1",  # shared address space (CGNAT)
        "0.0.0.0",  # unspecified
        "0.1.2.3",  # "this network"
        "192.0.0.1",  # IETF protocol assignments
        "192.0.2.1",  # documentation
        "198.51.100.1",
        "203.0.113.1",
        "198.18.0.1",  # benchmarking
        "224.0.0.1",  # multicast
        "239.255.255.250",
        "240.0.0.1",  # reserved
        "255.255.255.255",  # broadcast
        "::1",  # IPv6 loopback
        "::",  # IPv6 unspecified
        "fe80::1",  # IPv6 link-local
        "fc00::1",  # unique local
        "fd12:3456:789a::1",
        "ff02::1",  # IPv6 multicast
        "2001:db8::1",  # documentation
        "::ffff:127.0.0.1",  # IPv4-mapped loopback
        "::ffff:10.0.0.1",  # IPv4-mapped private
        "::ffff:169.254.169.254",
        "2002:7f00:1::",  # 6to4 embedding 127.0.0.1
        "2002:0a00:0001::",  # 6to4 embedding 10.0.0.1
        "64:ff9b::7f00:1",  # NAT64 embedding 127.0.0.1
        "64:ff9b::a9fe:a9fe",  # NAT64 embedding 169.254.169.254
        "not-an-ip",
        "",
    ],
)
def test_non_public_addresses_are_rejected(address: str) -> None:
    assert is_public_address(address) is False

    outcome = run(
        lambda request: pytest.fail("a request was sent"), addresses=[address]
    )

    # Includes unparseable resolver output ("not-an-ip", ""): treated as non-public.
    assert outcome.result.error_code is FetchErrorCode.UNSAFE_URL
    assert outcome.requests == []
    assert outcome.result.attempts == 1  # never retried
    assert outcome.sleeps == []


@pytest.mark.parametrize(
    "address",
    [
        "93.184.216.34",
        "8.8.8.8",
        "1.1.1.1",
        "151.101.1.69",
        "2606:2800:220:1:248:1893:25c8:1946",
        "2a00:1450:4001:81b::200e",
    ],
)
def test_public_addresses_are_accepted(address: str) -> None:
    assert is_public_address(address) is True
    assert (
        run(sequence(feed_response()), addresses=[address]).result.outcome
        is FetchOutcome.OK
    )


def test_one_non_public_address_among_public_ones_blocks_the_host() -> None:
    """A host that resolves to any private address is rejected outright."""
    outcome = run(
        lambda request: pytest.fail("a request was sent"),
        addresses=[PUBLIC_IP, "10.0.0.7"],
    )

    assert outcome.result.error_code is FetchErrorCode.UNSAFE_URL
    assert outcome.requests == []


def test_localhost_style_names_resolving_to_loopback_are_blocked() -> None:
    outcome = run(
        lambda request: pytest.fail("a request was sent"),
        "https://localhost.example.com/rss.xml",
        addresses=["127.0.0.1", "::1"],
    )

    assert outcome.result.error_code is FetchErrorCode.UNSAFE_URL


def test_scoped_ipv6_addresses_are_handled() -> None:
    outcome = run(lambda request: pytest.fail("sent"), addresses=["fe80::1%eth0"])

    assert outcome.result.error_code is FetchErrorCode.UNSAFE_URL


def test_dns_failure_is_a_retryable_connection_error() -> None:
    def resolver_failure(host: str, port: int) -> list[str]:
        raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")

    sleeps: list[float] = []
    result = fetch_feed(
        FEED_URL,
        transport=httpx.MockTransport(
            lambda request: pytest.fail("a request was sent")
        ),
        resolver=resolver_failure,
        sleep=sleeps.append,
    )

    assert result.error_code is FetchErrorCode.CONNECTION_ERROR
    assert result.attempts == 3
    assert sleeps == [1.0, 2.0]
    assert result.error_message == "connection error"  # generic, no host or DNS detail


def test_empty_dns_answer_is_a_connection_error_not_a_success() -> None:
    outcome = run(lambda request: pytest.fail("a request was sent"), addresses=[])

    assert outcome.result.error_code is FetchErrorCode.CONNECTION_ERROR
    assert outcome.requests == []


# --- Response size ------------------------------------------------------------------------------------


def test_response_exactly_at_the_limit_is_accepted() -> None:
    body = b"x" * 1000

    result = run(
        sequence(body_response(body)),
        config=FetchConfig(max_response_bytes=1000),
    ).result

    assert result.outcome is FetchOutcome.OK
    assert len(result.content) == 1000


def test_declared_content_length_over_the_limit_is_rejected_without_reading() -> None:
    class Exploding(httpx.SyncByteStream):
        def __iter__(self) -> Iterator[bytes]:
            raise AssertionError("the body must not be read")
            yield b""  # pragma: no cover

    response = httpx.Response(
        200, headers={"Content-Length": "999999999"}, stream=Exploding()
    )

    result = run(sequence(response), config=FetchConfig(max_response_bytes=1000)).result

    assert result.outcome is FetchOutcome.FAILED
    assert result.error_code is FetchErrorCode.RESPONSE_TOO_LARGE
    assert (result.attempts, result.status_code, result.content) == (1, 200, None)


def test_streamed_response_over_the_limit_stops_reading_early() -> None:
    consumed: list[int] = []

    def body() -> Iterator[bytes]:
        for _ in range(100):  # 10 MB offered, no Content-Length
            consumed.append(1)
            yield b"x" * 100_000

    result = run(
        sequence(httpx.Response(200, content=body())),
        config=FetchConfig(max_response_bytes=250_000),
    ).result

    assert result.error_code is FetchErrorCode.RESPONSE_TOO_LARGE
    assert result.content is None
    assert len(consumed) <= 4  # stopped after the limit was crossed, not after 100
    assert result.attempts == 1  # not retried


# --- No decompression: bounded memory -----------------------------------------------


def test_requests_ask_for_identity_encoding() -> None:
    (request,) = run(sequence(feed_response())).requests

    assert request.headers["accept-encoding"] == "identity"


@pytest.mark.parametrize(
    "encoding",
    [
        "gzip",
        "GZIP",
        "x-gzip",
        "deflate",
        "br",
        "zstd",
        "compress",
        "gzip, identity",
        "identity, gzip",
        "unknown",
    ],
)
def test_compressed_responses_are_rejected_without_reading_the_body(
    encoding: str,
) -> None:
    """The memory bound: nothing is ever decoded, so nothing can expand."""
    outcome = run(sequence(encoded_response(encoding)))

    result = outcome.result
    assert result.outcome is FetchOutcome.FAILED
    assert result.error_code is FetchErrorCode.INVALID_RESPONSE
    assert "Content-Encoding" in result.error_message
    assert (result.status_code, result.content, result.attempts) == (200, None, 1)
    assert outcome.sleeps == []  # not retried; UnreadableStream proves no read


def test_a_gzip_bomb_is_never_decompressed() -> None:
    bomb = gzip.compress(b"a" * 50_000_000)  # 50 MB of output from a tiny body
    assert len(bomb) < 100_000
    response = httpx.Response(
        200,
        headers={"Content-Encoding": "gzip", "Content-Length": str(len(bomb))},
        stream=httpx.ByteStream(bomb),
    )
    decoded: list[int] = []
    original = httpx.Response.iter_bytes

    def spy(self: httpx.Response, *args: object, **kwargs: object) -> Iterator[bytes]:
        decoded.append(1)
        return original(self, *args, **kwargs)

    httpx.Response.iter_bytes = spy  # type: ignore[method-assign]
    try:
        result = run(sequence(response)).result
    finally:
        httpx.Response.iter_bytes = original  # type: ignore[method-assign]

    assert result.error_code is FetchErrorCode.INVALID_RESPONSE
    assert decoded == []  # the decoding code path is never reached


@pytest.mark.parametrize("encoding", ["identity", "Identity", " identity ", ""])
def test_identity_or_absent_content_encoding_is_accepted(encoding: str) -> None:
    result = run(sequence(feed_response(**{"Content-Encoding": encoding}))).result

    assert (result.outcome, result.content) == (FetchOutcome.OK, RSS)


def test_body_bytes_are_returned_exactly_as_received() -> None:
    """Even gzip-looking bytes are untouched when no encoding is declared."""
    raw = gzip.compress(b"payload")

    result = run(sequence(body_response(raw))).result

    assert result.content == raw


def test_memory_stays_bounded_even_if_one_chunk_is_far_larger_than_the_limit() -> None:
    """A hostile transport chunk: the fetcher splits it and stops at the limit."""
    huge = b"x" * 10_000_000

    result = run(
        sequence(
            httpx.Response(200, stream=httpx.ByteStream(huge))  # no Content-Length
        ),
        config=FetchConfig(max_response_bytes=100_000),
    ).result

    assert result.error_code is FetchErrorCode.RESPONSE_TOO_LARGE
    assert result.content is None


def test_slow_trickle_hits_the_total_time_limit() -> None:
    clock = Clock()

    def body() -> Iterator[bytes]:
        for _ in range(10):
            clock.t += 30.0  # each chunk arrives 30 s after the last
            yield b"x" * 10

    result = run(
        sequence(
            httpx.Response(200, content=body()), httpx.Response(200, content=body())
        ),
        config=FetchConfig(total_timeout=50.0, max_attempts=2),
        monotonic=clock,
    ).result

    assert result.error_code is FetchErrorCode.TIMEOUT
    assert result.attempts == 2  # a stalled download is a transient failure
    assert result.content is None


# --- Total time limit: DNS, headers and the whole redirect chain ---------------------------------------------


def slow(
    clock: Clock, seconds: float, response: Callable[[], httpx.Response]
) -> Handler:
    """A handler that "takes" ``seconds`` of fake time before answering."""

    def handler(request: httpx.Request) -> httpx.Response:
        clock.t += seconds
        return response()

    return handler


def test_headers_arriving_after_the_deadline_time_out() -> None:
    clock = Clock()

    outcome = run(
        slow(clock, 70.0, feed_response),
        config=FetchConfig(max_attempts=1),  # total_timeout is 60 s
        monotonic=clock,
    )

    result = outcome.result
    assert result.outcome is FetchOutcome.FAILED
    assert result.error_code is FetchErrorCode.TIMEOUT
    assert result.error_message == "total time limit exceeded"
    assert result.content is None  # the late body is not used


def test_headers_within_the_deadline_are_fine() -> None:
    clock = Clock()

    result = run(
        slow(clock, 59.0, feed_response),
        config=FetchConfig(max_attempts=1),
        monotonic=clock,
    ).result

    assert result.outcome is FetchOutcome.OK


def test_a_late_response_is_a_transient_failure_and_the_next_attempt_gets_a_fresh_deadline() -> (
    None
):
    clock = Clock()
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            clock.t += 70.0  # the first attempt blows its deadline
        return feed_response()

    outcome = run(handler, monotonic=clock)

    assert (outcome.result.outcome, outcome.result.attempts) == (FetchOutcome.OK, 2)
    assert outcome.sleeps == [1.0]


def test_each_request_gets_only_the_time_that_is_left() -> None:
    clock = Clock()
    timeouts: list[dict[str, float]] = []
    hops = iter(range(10))

    def handler(request: httpx.Request) -> httpx.Response:
        timeouts.append(dict(request.extensions["timeout"]))
        if next(hops) < 2:
            clock.t += 25.0  # two slow redirect hops...
            return httpx.Response(302, headers={"Location": f"/hop{len(timeouts)}"})
        clock.t += 5.0  # ...then a quick final answer, inside the 10 s that remain
        return feed_response()

    outcome = run(handler, config=FetchConfig(max_attempts=1), monotonic=clock)

    # 60 s deadline: 60 left, then 35 left, then 10 left.
    assert [t["read"] for t in timeouts] == [30.0, 30.0, 10.0]
    assert [t["connect"] for t in timeouts] == [5.0, 5.0, 5.0]
    assert [t["write"] for t in timeouts] == [5.0, 5.0, 5.0]
    assert [t["pool"] for t in timeouts] == [5.0, 5.0, 5.0]
    assert outcome.result.outcome is FetchOutcome.OK


def test_short_remaining_time_shrinks_connect_and_read_timeouts() -> None:
    clock = Clock()
    timeouts: list[dict[str, float]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        timeouts.append(dict(request.extensions["timeout"]))
        clock.t += 58.0
        return (
            httpx.Response(302, headers={"Location": "/next"})
            if len(timeouts) == 1
            else feed_response()
        )

    run(handler, config=FetchConfig(max_attempts=1), monotonic=clock)

    assert timeouts[1] == {"connect": 2.0, "read": 2.0, "write": 2.0, "pool": 2.0}


def test_a_redirect_chain_cannot_exceed_the_total_limit() -> None:
    clock = Clock()
    counter = iter(range(100))

    def handler(request: httpx.Request) -> httpx.Response:
        clock.t += 25.0  # each hop is slow but individually well within read_timeout
        return httpx.Response(302, headers={"Location": f"/hop{next(counter)}"})

    outcome = run(handler, config=FetchConfig(max_attempts=1), monotonic=clock)

    result = outcome.result
    assert result.error_code is FetchErrorCode.TIMEOUT
    assert len(outcome.requests) == 3  # not the 6 the redirect limit would allow
    assert result.redirects == 2  # the third answer arrived too late to be followed
    assert result.attempts == 1


def test_no_request_is_sent_once_the_deadline_has_been_reached() -> None:
    clock = Clock()

    def handler(request: httpx.Request) -> httpx.Response:
        clock.t += 60.0  # exactly the whole budget, then a redirect
        return httpx.Response(302, headers={"Location": "/next"})

    outcome = run(handler, config=FetchConfig(max_attempts=1), monotonic=clock)

    assert len(outcome.requests) == 1  # the second hop was never started
    assert outcome.result.error_code is FetchErrorCode.TIMEOUT


def test_slow_dns_counts_against_the_total_limit() -> None:
    clock = Clock()

    def slow_lookup(host: str, port: int) -> None:
        clock.t += 70.0

    outcome = run(
        lambda request: pytest.fail("the lookup already used up the time limit"),
        on_resolve=slow_lookup,
        config=FetchConfig(max_attempts=1),
        monotonic=clock,
    )

    assert outcome.result.error_code is FetchErrorCode.TIMEOUT
    assert outcome.requests == []


def test_dns_time_is_shared_with_the_rest_of_the_redirect_chain() -> None:
    clock = Clock()

    def lookup(host: str, port: int) -> None:
        clock.t += 25.0  # every hop needs a 25 s lookup

    outcome = run(
        routes(
            {
                "feeds.example.com/rss.xml": redirect("/a"),
                "feeds.example.com/a": redirect("/b"),
                "feeds.example.com/b": feed_response,
            }
        ),
        on_resolve=lookup,
        config=FetchConfig(max_attempts=1),
        monotonic=clock,
    )

    # Lookups at t=25 and t=50 fit in the 60 s budget; the third (t=75) does not.
    assert outcome.result.error_code is FetchErrorCode.TIMEOUT
    assert outcome.hosts() == ["feeds.example.com", "feeds.example.com"]


def test_a_blocking_dns_lookup_is_abandoned_at_the_deadline() -> None:
    """Real time: the lookup never returns, yet the fetch finishes on schedule."""
    release = threading.Event()

    def blocked_lookup(host: str, port: int) -> None:
        release.wait(timeout=30)  # a stuck resolver

    started = time.monotonic()
    try:
        outcome = run(
            lambda request: pytest.fail("no request may be sent"),
            on_resolve=blocked_lookup,
            config=FetchConfig(total_timeout=0.3, max_attempts=1),
        )
        elapsed = time.monotonic() - started
    finally:
        release.set()  # let the abandoned worker thread finish

    assert outcome.result.error_code is FetchErrorCode.TIMEOUT
    assert outcome.requests == []
    assert elapsed < 5.0  # nowhere near the 30 s the lookup would have blocked


def timeouts_of(request: httpx.Request) -> dict[str, float]:
    return dict(request.extensions["timeout"])


def test_dns_time_is_deducted_from_the_connection_timeouts() -> None:
    clock = Clock()

    def lookup(host: str, port: int) -> None:
        clock.t += 58.0  # DNS uses 58 of the 60 s budget

    outcome = run(
        sequence(feed_response()),
        on_resolve=lookup,
        config=FetchConfig(max_attempts=1),
        monotonic=clock,
    )

    (request,) = outcome.requests
    # Before DNS these were connect=5, read=30; the inner transport must see 2 s.
    assert timeouts_of(request) == {
        "connect": 2.0,
        "read": 2.0,
        "write": 2.0,
        "pool": 2.0,
    }
    assert outcome.result.outcome is FetchOutcome.OK


def test_a_fast_dns_lookup_leaves_the_configured_timeouts_untouched() -> None:
    clock = Clock()

    def lookup(host: str, port: int) -> None:
        clock.t += 1.0

    (request,) = run(
        sequence(feed_response()), on_resolve=lookup, monotonic=clock
    ).requests

    assert timeouts_of(request) == {
        "connect": 5.0,
        "read": 30.0,
        "write": 5.0,
        "pool": 5.0,
    }


def test_dns_that_finishes_exactly_at_the_deadline_starts_no_connection() -> None:
    clock = Clock()

    def lookup(host: str, port: int) -> None:
        clock.t += 60.0  # the whole budget, to the second

    outcome = run(
        lambda request: pytest.fail("no connection may start at the deadline"),
        on_resolve=lookup,
        config=FetchConfig(max_attempts=1),
        monotonic=clock,
    )

    assert outcome.requests == []
    assert outcome.result.error_code is FetchErrorCode.TIMEOUT


def test_a_failed_connection_attempt_reduces_the_time_for_the_next_address() -> None:
    clock = Clock()
    seen: list[dict[str, float]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(timeouts_of(request))
        if len(seen) == 1:
            clock.t += 57.0  # the first address hangs for 57 s, then refuses
            raise httpx.ConnectError("refused")
        return feed_response()

    outcome = run(
        handler,
        addresses=[PUBLIC_IPV6, PUBLIC_IP],
        config=FetchConfig(max_attempts=1),
        monotonic=clock,
    )

    assert [r.url.host for r in outcome.requests] == [PUBLIC_IPV6, PUBLIC_IP]
    assert seen[0] == {"connect": 5.0, "read": 30.0, "write": 5.0, "pool": 5.0}
    assert seen[1] == {
        "connect": 3.0,
        "read": 3.0,
        "write": 3.0,
        "pool": 3.0,
    }  # 3 s left
    assert outcome.result.outcome is FetchOutcome.OK


def test_fallback_addresses_each_get_only_what_is_left() -> None:
    clock = Clock()
    seen: list[dict[str, float]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(timeouts_of(request))
        if len(seen) < 3:
            clock.t += 20.0
            raise httpx.ConnectTimeout("slow")
        return feed_response()

    run(
        handler,
        addresses=["151.101.1.69", "8.8.8.8", PUBLIC_IP],
        config=FetchConfig(max_attempts=1),
        monotonic=clock,
    )

    assert [t["read"] for t in seen] == [30.0, 30.0, 20.0]  # 60, 40, 20 s left
    assert [t["connect"] for t in seen] == [5.0, 5.0, 5.0]


def test_no_fallback_connection_starts_after_the_deadline() -> None:
    clock = Clock()

    def handler(request: httpx.Request) -> httpx.Response:
        clock.t += 61.0  # the first address consumes the whole budget (and more)
        raise httpx.ConnectError("refused")

    outcome = run(
        handler,
        addresses=[PUBLIC_IPV6, PUBLIC_IP, "8.8.8.8"],
        config=FetchConfig(max_attempts=1),
        monotonic=clock,
    )

    assert len(outcome.requests) == 1  # the other two validated addresses are skipped
    assert outcome.result.error_code is FetchErrorCode.TIMEOUT
    assert outcome.result.error_message == "request timed out"


def test_no_fallback_connection_starts_when_the_budget_is_exactly_spent() -> None:
    clock = Clock()

    def handler(request: httpx.Request) -> httpx.Response:
        clock.t += 60.0
        raise httpx.ConnectTimeout("slow")

    outcome = run(
        handler,
        addresses=[PUBLIC_IPV6, PUBLIC_IP],
        config=FetchConfig(max_attempts=1),
        monotonic=clock,
    )

    assert len(outcome.requests) == 1
    assert outcome.result.error_code is FetchErrorCode.TIMEOUT


def test_a_retry_starts_with_a_fresh_budget_after_an_exhausted_attempt() -> None:
    clock = Clock()
    seen: list[dict[str, float]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(timeouts_of(request))
        if len(seen) == 1:
            clock.t += 61.0
            raise httpx.ConnectError("refused")
        return feed_response()

    outcome = run(handler, addresses=[PUBLIC_IPV6, PUBLIC_IP], monotonic=clock)

    assert (outcome.result.outcome, outcome.result.attempts) == (FetchOutcome.OK, 2)
    assert len(outcome.requests) == 2  # one per attempt: no fallback in the first
    assert seen[1] == {"connect": 5.0, "read": 30.0, "write": 5.0, "pool": 5.0}


def test_tls_errors_still_stop_fallback_and_are_not_reported_as_timeouts() -> None:
    clock = Clock()

    def handler(request: httpx.Request) -> httpx.Response:
        clock.t += 5.0
        try:
            raise ssl.SSLCertVerificationError("bad certificate")
        except ssl.SSLCertVerificationError as cause:
            error = httpx.ConnectError("TLS failed")
            error.__cause__ = cause
            raise error from cause

    outcome = run(handler, addresses=[PUBLIC_IPV6, PUBLIC_IP], monotonic=clock)

    assert outcome.result.error_code is FetchErrorCode.TLS_ERROR
    assert len(outcome.requests) == 1


def test_timeout_limiting_handles_missing_and_unlimited_values() -> None:
    assert fetcher._limit_timeouts(None, 7.0) == {
        "connect": 7.0, "read": 7.0, "write": 7.0, "pool": 7.0
    }  # fmt: skip
    assert fetcher._limit_timeouts({"connect": None, "read": 30.0, "write": 1.0}, 7.0) == {
        "connect": 7.0, "read": 7.0, "write": 1.0, "pool": 7.0
    }  # fmt: skip


def test_an_unlimited_dns_failure_is_still_a_connection_error_not_a_timeout() -> None:
    def failing_lookup(host: str, port: int) -> None:
        raise socket.gaierror(socket.EAI_NONAME, "no such host")

    outcome = run(
        lambda request: pytest.fail("no request may be sent"),
        on_resolve=failing_lookup,
        config=FetchConfig(max_attempts=1),
    )

    assert outcome.result.error_code is FetchErrorCode.CONNECTION_ERROR


def test_the_deadline_extension_is_not_passed_to_the_inner_transport() -> None:
    (request,) = run(sequence(feed_response())).requests

    assert "feedmind_deadline" not in request.extensions
    assert request.extensions["sni_hostname"] == "feeds.example.com"
    assert "timeout" in request.extensions


def test_dns_worker_threads_are_released_when_the_fetch_ends() -> None:
    before = {t.name for t in threading.enumerate() if t.name.startswith("feed-dns")}

    run(sequence(feed_response()))
    time.sleep(0.2)  # idle workers exit shortly after shutdown

    after = {t.name for t in threading.enumerate() if t.name.startswith("feed-dns")}
    assert after <= before


# --- Redirect information --------------------------------------------------------------------------------------


@pytest.mark.parametrize("status", [301, 308])
def test_permanent_redirects_are_identified(status: int) -> None:
    outcome = run(
        routes(
            {
                "feeds.example.com/rss.xml": redirect(
                    "https://feeds.example.com/new.xml", status
                ),
                "feeds.example.com/new.xml": feed_response,
            }
        )
    )

    result = outcome.result
    assert result.outcome is FetchOutcome.OK
    assert result.redirect_chain == (
        RedirectHop(status, FEED_URL, "https://feeds.example.com/new.xml"),
    )
    assert result.redirect_chain[0].permanent is True
    assert result.permanent_redirect is True
    assert result.permanent_redirect_url == "https://feeds.example.com/new.xml"
    assert result.url == FEED_URL  # the requested (stored) URL is never altered
    assert result.final_url == "https://feeds.example.com/new.xml"
    assert result.redirects == 1


@pytest.mark.parametrize("status", [302, 303, 307])
def test_temporary_redirects_are_not_permanent(status: int) -> None:
    outcome = run(
        routes(
            {
                "feeds.example.com/rss.xml": redirect("/tmp.xml", status),
                "feeds.example.com/tmp.xml": feed_response,
            }
        )
    )

    result = outcome.result
    assert result.outcome is FetchOutcome.OK
    assert result.redirect_chain[0].status_code == status
    assert result.redirect_chain[0].permanent is False
    assert result.permanent_redirect is False
    assert result.permanent_redirect_url is None
    assert result.final_url == "https://feeds.example.com/tmp.xml"  # still followed


def test_no_redirect_means_an_empty_chain() -> None:
    result = run(sequence(feed_response())).result

    assert result.redirect_chain == ()
    assert (
        result.redirects,
        result.permanent_redirect,
        result.permanent_redirect_url,
    ) == (0, False, None)


def test_relative_locations_are_recorded_as_absolute_urls() -> None:
    outcome = run(
        routes(
            {
                "feeds.example.com/rss.xml": redirect("/moved/feed.xml", 301),
                "feeds.example.com/moved/feed.xml": feed_response,
            }
        )
    )

    (hop,) = outcome.result.redirect_chain
    assert hop.from_url == FEED_URL
    assert hop.to_url == "https://feeds.example.com/moved/feed.xml"


@pytest.mark.parametrize(
    ("statuses", "expected_target_index"),
    [
        ((301, 302), 0),  # moved permanently, then a temporary hop: the 301 target
        ((308, 301, 302), 1),  # two permanent hops, then temporary: the 2nd target
        ((301, 308, 301), 2),  # all permanent: the last target
        ((302, 301), None),  # temporary first: the requested URL did not move
        ((307, 308), None),
        ((302,), None),
    ],
)
def test_permanent_redirect_url_is_the_end_of_the_leading_permanent_run(
    statuses: tuple[int, ...], expected_target_index: int | None
) -> None:
    steps = [
        httpx.Response(s, headers={"Location": f"/h{n}"})
        for n, s in enumerate(statuses)
    ]

    result = run(sequence(*steps, feed_response())).result

    assert result.redirects == len(statuses)
    assert [hop.status_code for hop in result.redirect_chain] == list(statuses)
    if expected_target_index is None:
        assert result.permanent_redirect_url is None
    else:
        expected = f"https://feeds.example.com/h{expected_target_index}"
        assert result.permanent_redirect_url == expected
        assert result.redirect_chain[expected_target_index].to_url == expected


def test_redirect_information_is_kept_when_the_final_response_fails() -> None:
    outcome = run(
        routes(
            {
                "feeds.example.com/rss.xml": redirect("/gone.xml", 301),
                "feeds.example.com/gone.xml": lambda: httpx.Response(404),
            }
        )
    )

    result = outcome.result
    assert result.error_code is FetchErrorCode.CLIENT_ERROR
    assert result.permanent_redirect_url == "https://feeds.example.com/gone.xml"
    assert result.final_url == "https://feeds.example.com/gone.xml"


def test_redirect_information_is_kept_for_304_responses() -> None:
    outcome = run(
        routes(
            {
                "feeds.example.com/rss.xml": redirect("/new.xml", 308),
                "feeds.example.com/new.xml": lambda: httpx.Response(304),
            }
        ),
        etag='"v1"',
    )

    result = outcome.result
    assert result.outcome is FetchOutcome.NOT_MODIFIED
    assert result.permanent_redirect_url == "https://feeds.example.com/new.xml"


def test_redirect_information_is_kept_when_the_limit_is_exceeded() -> None:
    counter = iter(range(100))

    result = run(
        lambda request: httpx.Response(301, headers={"Location": f"/p{next(counter)}"})
    ).result

    assert result.error_code is FetchErrorCode.TOO_MANY_REDIRECTS
    assert result.redirects == 5
    assert result.permanent_redirect_url == "https://feeds.example.com/p4"


def test_an_unsafe_redirect_target_is_not_recorded_as_followed() -> None:
    outcome = run(
        routes(
            {"feeds.example.com/rss.xml": redirect("http://feeds.example.com/x", 301)}
        )
    )

    result = outcome.result
    assert result.error_code is FetchErrorCode.UNSAFE_URL
    assert result.redirect_chain == ()
    assert result.permanent_redirect is False


def test_only_the_final_attempts_redirects_are_reported_after_a_retry() -> None:
    outcome = run(
        sequence(
            httpx.Response(301, headers={"Location": "/a"}),
            httpx.Response(503),
            httpx.Response(302, headers={"Location": "/b"}),
            feed_response(),
        )
    )

    result = outcome.result
    assert result.attempts == 2
    assert [(h.status_code, h.to_url) for h in result.redirect_chain] == [
        (302, "https://feeds.example.com/b")
    ]
    assert result.permanent_redirect is False


def test_redirect_hop_is_immutable() -> None:
    hop = RedirectHop(301, "https://a.example.com/", "https://b.example.com/")

    with pytest.raises(AttributeError):
        hop.status_code = 302  # type: ignore[misc]
    assert hop.permanent is True


def test_error_messages_do_not_contain_redirect_urls() -> None:
    result = run(
        routes(
            {
                "feeds.example.com/rss.xml": redirect("/secret-token-path", 301),
                "feeds.example.com/secret-token-path": lambda: httpx.Response(404),
            }
        )
    ).result

    assert "secret-token-path" not in (result.error_message or "")


# --- Transient network failures ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (httpx.ReadTimeout("slow"), FetchErrorCode.TIMEOUT),
        (httpx.ConnectTimeout("slow"), FetchErrorCode.TIMEOUT),
        (httpx.WriteTimeout("slow"), FetchErrorCode.TIMEOUT),
        (httpx.PoolTimeout("busy"), FetchErrorCode.TIMEOUT),
        (httpx.ConnectError("refused"), FetchErrorCode.CONNECTION_ERROR),
        (httpx.ReadError("reset"), FetchErrorCode.CONNECTION_ERROR),
        (httpx.RemoteProtocolError("bad framing"), FetchErrorCode.CONNECTION_ERROR),
        (httpx.NetworkError("down"), FetchErrorCode.CONNECTION_ERROR),
    ],
)
def test_transient_failures_are_retried_with_backoff_then_reported(
    error: Exception, code: FetchErrorCode
) -> None:
    outcome = run(sequence(error, error, error))

    result = outcome.result
    assert result.outcome is FetchOutcome.FAILED
    assert result.error_code is code
    assert result.attempts == 3
    assert len(outcome.requests) == 3
    assert outcome.sleeps == [1.0, 2.0]  # no sleep after the final attempt
    assert result.status_code is None and result.content is None


def test_transient_failure_then_success() -> None:
    outcome = run(sequence(httpx.ReadTimeout("slow"), feed_response(ETag='"ok"')))

    result = outcome.result
    assert result.outcome is FetchOutcome.OK
    assert result.attempts == 2
    assert result.etag == '"ok"'
    assert outcome.sleeps == [1.0]


def test_connect_error_is_retried_then_succeeds_on_the_last_attempt() -> None:
    outcome = run(
        sequence(httpx.ConnectError("a"), httpx.ConnectError("b"), feed_response())
    )

    assert (outcome.result.outcome, outcome.result.attempts) == (FetchOutcome.OK, 3)
    assert outcome.sleeps == [1.0, 2.0]


def test_certificate_errors_are_final_and_not_retried() -> None:
    try:
        raise ssl.SSLCertVerificationError("certificate verify failed")
    except ssl.SSLCertVerificationError as cause:
        error = httpx.ConnectError("TLS handshake failed")
        error.__cause__ = cause

    outcome = run(sequence(error), addresses=[PUBLIC_IP, PUBLIC_IPV6])

    assert outcome.result.error_code is FetchErrorCode.TLS_ERROR
    assert outcome.result.attempts == 1
    assert len(outcome.requests) == 1  # the second address was not tried either
    assert outcome.sleeps == []


def test_error_messages_never_contain_the_url_or_addresses() -> None:
    url = "https://feeds.example.com/rss.xml?token=SECRET-TOKEN"
    for step in (httpx.ReadTimeout("x"), httpx.ConnectError("y")):
        result = run(sequence(step, step, step), url).result
        text = f"{result.error_message} {result.error_code}"
        assert "SECRET-TOKEN" not in text and "feeds.example.com" not in text
        assert PUBLIC_IP not in text


# --- HTTP status handling and retry policy -------------------------------------------------------------------


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504, 599])
def test_retryable_statuses_are_retried_then_reported(status: int) -> None:
    outcome = run(sequence(*[httpx.Response(status) for _ in range(3)]))

    result = outcome.result
    assert result.outcome is FetchOutcome.FAILED
    assert result.status_code == status
    assert result.error_code is (
        FetchErrorCode.RATE_LIMITED if status == 429 else FetchErrorCode.SERVER_ERROR
    )
    assert result.attempts == 3 and len(outcome.requests) == 3
    assert outcome.sleeps == [1.0, 2.0]


@pytest.mark.parametrize("status", [429, 500, 503])
def test_retryable_status_then_success(status: int) -> None:
    outcome = run(sequence(httpx.Response(status), feed_response()))

    assert (outcome.result.outcome, outcome.result.attempts) == (FetchOutcome.OK, 2)
    assert outcome.sleeps == [1.0]


@pytest.mark.parametrize("status", [400, 401, 403, 404, 405, 406, 408, 410, 418, 451])
def test_ordinary_client_errors_are_not_retried(status: int) -> None:
    outcome = run(sequence(httpx.Response(status)))

    result = outcome.result
    assert result.outcome is FetchOutcome.FAILED
    assert result.error_code is FetchErrorCode.CLIENT_ERROR
    assert result.status_code == status
    assert result.attempts == 1 and len(outcome.requests) == 1
    assert outcome.sleeps == []
    assert result.error_message == f"HTTP {status}"


@pytest.mark.parametrize("status", [204, 205, 206, 300, 305])
def test_other_unexpected_statuses_are_final(status: int) -> None:
    outcome = run(sequence(httpx.Response(status)))

    assert outcome.result.error_code is FetchErrorCode.UNEXPECTED_STATUS
    assert outcome.result.attempts == 1


def test_single_attempt_configuration_never_retries() -> None:
    outcome = run(sequence(httpx.Response(503)), config=FetchConfig(max_attempts=1))

    assert (outcome.result.attempts, outcome.sleeps) == (1, [])


def test_retry_restarts_the_whole_redirect_chain() -> None:
    outcome = run(
        sequence(
            httpx.Response(302, headers={"Location": "/moved"}),
            httpx.Response(503),
            httpx.Response(302, headers={"Location": "/moved"}),
            feed_response(),
        )
    )

    assert outcome.paths() == ["/rss.xml", "/moved", "/rss.xml", "/moved"]
    assert (
        outcome.result.outcome,
        outcome.result.attempts,
        outcome.result.redirects,
    ) == (FetchOutcome.OK, 2, 1)


def test_backoff_is_exponential_and_capped() -> None:
    config = FetchConfig(
        max_attempts=6, backoff_base=1.0, backoff_factor=2.0, backoff_max=5.0
    )

    outcome = run(sequence(*[httpx.Response(500) for _ in range(6)]), config=config)

    assert outcome.sleeps == [1.0, 2.0, 4.0, 5.0, 5.0]
    assert outcome.result.attempts == 6


# --- Retry-After ----------------------------------------------------------------------------------------------


def test_retry_after_seconds_extends_the_wait() -> None:
    outcome = run(
        sequence(httpx.Response(429, headers={"Retry-After": "7"}), feed_response())
    )

    assert outcome.sleeps == [7.0]  # longer than the 1 s backoff
    assert outcome.result.outcome is FetchOutcome.OK


def test_retry_after_shorter_than_the_backoff_does_not_shorten_it() -> None:
    outcome = run(
        sequence(
            httpx.Response(503, headers={"Retry-After": "0"}),
            httpx.Response(503, headers={"Retry-After": "1"}),
            feed_response(),
        )
    )

    assert outcome.sleeps == [1.0, 2.0]


def test_retry_after_is_capped() -> None:
    outcome = run(
        sequence(httpx.Response(429, headers={"Retry-After": "3600"}), feed_response())
    )

    assert outcome.sleeps == [60.0]  # capped at retry_after_max


def test_retry_after_cap_is_configurable() -> None:
    outcome = run(
        sequence(httpx.Response(429, headers={"Retry-After": "3600"}), feed_response()),
        config=FetchConfig(retry_after_max=10.0),
    )

    assert outcome.sleeps == [10.0]


def test_retry_after_http_date() -> None:
    outcome = run(
        sequence(
            httpx.Response(
                503, headers={"Retry-After": "Mon, 23 Nov 2026 12:00:20 GMT"}
            ),
            feed_response(),
        )
    )

    assert outcome.sleeps == [20.0]  # 20 s after the injected "now"


def test_retry_after_date_in_the_past_falls_back_to_backoff() -> None:
    outcome = run(
        sequence(
            httpx.Response(
                503, headers={"Retry-After": "Mon, 23 Nov 2026 11:00:00 GMT"}
            ),
            feed_response(),
        )
    )

    assert outcome.sleeps == [1.0]


@pytest.mark.parametrize(
    "value", ["soon", "", "-5", "1.5", "1e3", "0x10", "Not, a date", "9" * 40]
)
def test_invalid_retry_after_values_are_ignored(value: str) -> None:
    outcome = run(
        sequence(httpx.Response(429, headers={"Retry-After": value}), feed_response())
    )

    assert outcome.sleeps == [1.0]  # unusable value: the normal backoff applies


def test_final_failure_reports_the_servers_retry_after() -> None:
    result = run(
        sequence(
            *[httpx.Response(429, headers={"Retry-After": "120"}) for _ in range(3)]
        )
    ).result

    assert result.error_code is FetchErrorCode.RATE_LIMITED
    assert result.retry_after == 120.0  # uncapped, for later scheduling


def test_retry_after_is_ignored_for_non_retryable_errors() -> None:
    outcome = run(sequence(httpx.Response(404, headers={"Retry-After": "30"})))

    assert outcome.result.attempts == 1 and outcome.sleeps == []


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("0", 0.0),
        ("120", 120.0),
        (" 45 ", 45.0),
        ("Mon, 23 Nov 2026 12:01:00 GMT", 60.0),
        ("Mon, 23 Nov 2026 11:59:00 GMT", 0.0),
        ("Mon, 23 Nov 2026 12:01:00 +0000", 60.0),
        (None, None),
        ("soon", None),
        ("-1", None),
        ("", None),
    ],
)
def test_parse_retry_after(value: str | None, expected: float | None) -> None:
    assert parse_retry_after(value, NOW) == expected


# --- Configuration ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "overrides",
    [
        {"connect_timeout": 0},
        {"read_timeout": -1},
        {"total_timeout": 0},
        {"max_response_bytes": 0},
        {"max_attempts": 0},
        {"max_redirects": -1},
        {"backoff_base": 0},
        {"backoff_factor": 0},
        {"backoff_max": 0},
        {"retry_after_max": 0},
        {"allowed_ports": frozenset()},
    ],
)
def test_invalid_configuration_is_rejected(overrides: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        FetchConfig(**overrides)  # type: ignore[arg-type]


def test_default_policy() -> None:
    config = FetchConfig()

    assert (config.max_attempts, config.backoff_base, config.backoff_factor) == (
        3,
        1.0,
        2.0,
    )
    assert (config.max_redirects, config.max_response_bytes) == (5, 5 * 1024 * 1024)
    assert config.allowed_ports == frozenset({443})
    assert config.retry_after_max == 60.0
    assert config.connect_timeout < config.read_timeout < config.total_timeout


def test_timeouts_are_applied_to_the_client(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[httpx.Timeout] = []
    real_client = httpx.Client

    def spy(*args: object, **kwargs: object) -> httpx.Client:
        captured.append(kwargs["timeout"])  # type: ignore[arg-type]
        return real_client(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(fetcher.httpx, "Client", spy)

    run(
        sequence(feed_response()),
        config=FetchConfig(connect_timeout=2.0, read_timeout=7.0),
    )

    (timeout,) = captured
    assert (timeout.connect, timeout.read) == (2.0, 7.0)
    assert timeout.write is not None and timeout.pool is not None


def test_client_never_follows_redirects_itself(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[dict[str, object]] = []
    real_client = httpx.Client

    def spy(*args: object, **kwargs: object) -> httpx.Client:
        captured.append(kwargs)
        return real_client(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(fetcher.httpx, "Client", spy)

    run(sequence(feed_response()))

    assert captured[0]["follow_redirects"] is False
    assert isinstance(captured[0]["transport"], fetcher._SafeTransport)


# --- Structure -------------------------------------------------------------------------------------------------------


def test_result_is_immutable() -> None:
    result = run(sequence(feed_response())).result

    with pytest.raises(AttributeError):
        result.status_code = 500  # type: ignore[misc]


def test_fetcher_has_no_database_or_application_layer_dependencies() -> None:
    tree = ast.parse(Path(fetcher.__file__).read_text(encoding="utf-8"))
    imported = {
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module
    } | {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }

    assert not {
        m
        for m in imported
        if m.startswith(
            (
                "sqlalchemy",
                "app.models",
                "app.db",
                "app.repositories",
                "app.services",
                "app.api",
            )
        )
    }
    assert "feedparser" not in imported  # parsing is a separate layer
    assert not any(
        isinstance(node, ast.Attribute) and node.attr in {"commit", "rollback"}
        for node in ast.walk(tree)
    )


def test_certificate_verification_is_never_disabled() -> None:
    source = Path(fetcher.__file__).read_text(encoding="utf-8")

    assert "verify=False" not in source and "verify = False" not in source
    assert "CERT_NONE" not in source and "check_hostname" not in source
