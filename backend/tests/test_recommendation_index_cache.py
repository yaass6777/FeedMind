"""The API's cached TF-IDF index: lazy build, reuse, expiry and failed rebuilds.

A fake monotonic clock drives expiry; builders return prepared indexes or raise.
"""

import logging
import threading
from collections.abc import Callable

import pytest
from conftest import app_settings

from app import main
from app.recommendation.index_cache import TfidfIndexCache
from app.recommendation.vectors import ArticleDocument, TfidfIndex, build_tfidf_index

TTL = 300.0


class Clock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


class Builder:
    """Each call returns (or raises) the next prepared result."""

    def __init__(
        self,
        *results: TfidfIndex | BaseException,
        during: Callable[[], None] | None = None,
    ) -> None:
        self.results = list(results)
        self.during = during
        self.calls = 0

    def __call__(self) -> TfidfIndex:
        self.calls += 1
        if self.during is not None:
            self.during()
        result = self.results.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result


def make_index(*titles: str) -> TfidfIndex:
    return build_tfidf_index(
        ArticleDocument(id=number, title=title)
        for number, title in enumerate(titles, start=1)
    )


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def cache(clock: Clock) -> TfidfIndexCache:
    return TfidfIndexCache(ttl_seconds=TTL, clock=clock)


def test_the_index_is_built_by_the_first_request(clock: Clock) -> None:
    index = make_index("first")
    built = Builder(index)

    cache = TfidfIndexCache(ttl_seconds=TTL, clock=clock)

    assert built.calls == 0  # nothing is built in advance
    assert cache.get(built) is index
    assert built.calls == 1


def test_the_index_is_reused_until_the_ttl_has_passed(
    cache: TfidfIndexCache, clock: Clock
) -> None:
    index = make_index("first")
    built = Builder(index, make_index("second"))
    cache.get(built)

    for elapsed in (0.0, 1.0, TTL - 0.001):
        clock.now = 1_000.0 + elapsed
        assert cache.get(built) is index
    assert built.calls == 1


def test_the_first_request_at_or_after_expiry_rebuilds_it(
    cache: TfidfIndexCache, clock: Clock
) -> None:
    first, second, third = make_index("a"), make_index("b"), make_index("c")
    built = Builder(first, second, third)
    cache.get(built)

    clock.now += TTL  # exactly the TTL: expired
    assert cache.get(built) is second
    clock.now += TTL - 1
    assert cache.get(built) is second  # the TTL restarts at the rebuild
    clock.now += 10 * TTL
    assert cache.get(built) is third
    assert built.calls == 3


def test_the_ttl_counts_from_the_end_of_the_build(
    cache: TfidfIndexCache, clock: Clock
) -> None:
    def slow() -> None:
        clock.now += 5.0  # the build takes five seconds

    index = make_index("first")
    built = Builder(index, make_index("second"), during=slow)
    cache.get(built)  # started at 1000, finished at 1005

    clock.now = 1_000.0 + TTL + 4.0
    assert cache.get(built) is index
    clock.now = 1_000.0 + TTL + 5.0
    assert cache.get(built) is not index
    assert built.calls == 2


def test_a_failed_rebuild_keeps_the_previous_index(
    cache: TfidfIndexCache, clock: Clock, caplog: pytest.LogCaptureFixture
) -> None:
    previous, fresh = make_index("previous"), make_index("fresh")
    built = Builder(previous, RuntimeError("database unavailable"), fresh)
    cache.get(built)
    clock.now += TTL

    with caplog.at_level(logging.ERROR, logger="app.recommendation.index_cache"):
        assert cache.get(built) is previous

    assert built.calls == 2
    (record,) = caplog.records
    assert "keeping the previous index" in record.getMessage()
    assert record.exc_info is not None
    assert "database unavailable" in str(record.exc_info[1])


def test_after_a_failed_rebuild_the_next_attempt_waits_one_ttl(
    cache: TfidfIndexCache, clock: Clock
) -> None:
    previous, fresh = make_index("previous"), make_index("fresh")
    built = Builder(previous, RuntimeError("boom"), fresh)
    cache.get(built)
    clock.now += TTL
    cache.get(built)  # the rebuild fails

    clock.now += TTL - 1
    assert cache.get(built) is previous
    assert built.calls == 2  # no new attempt on every request
    clock.now += 1
    assert cache.get(built) is fresh
    assert built.calls == 3


def test_a_failed_first_build_raises_and_the_next_request_retries(
    cache: TfidfIndexCache,
) -> None:
    index = make_index("first")
    built = Builder(RuntimeError("boom"), index)

    with pytest.raises(RuntimeError, match="boom"):
        cache.get(built)

    assert cache.get(built) is index  # no TTL wait: nothing was cached
    assert built.calls == 2


def test_only_exceptions_fall_back_to_the_previous_index(
    cache: TfidfIndexCache, clock: Clock
) -> None:
    previous = make_index("previous")
    built = Builder(previous, KeyboardInterrupt())
    cache.get(built)
    clock.now += TTL

    with pytest.raises(KeyboardInterrupt):
        cache.get(built)


def test_concurrent_first_requests_build_the_index_once(clock: Clock) -> None:
    cache = TfidfIndexCache(ttl_seconds=TTL, clock=clock)
    index = make_index("shared")
    started, release = threading.Event(), threading.Event()

    def hold() -> None:
        started.set()
        release.wait(timeout=5)

    built = Builder(index, make_index("unused"), during=hold)
    results: list[TfidfIndex] = []

    def request() -> None:
        results.append(cache.get(built))

    first = threading.Thread(target=request)
    first.start()
    assert started.wait(timeout=5)
    others = [threading.Thread(target=request) for _ in range(4)]
    for thread in others:
        thread.start()
    release.set()
    for thread in (first, *others):
        thread.join(timeout=5)

    assert built.calls == 1
    assert len(results) == 5
    assert all(result is index for result in results)


@pytest.mark.parametrize("ttl", [0, -1, -0.5])
def test_the_ttl_must_be_positive(ttl: float) -> None:
    with pytest.raises(ValueError, match="ttl_seconds must be positive"):
        TfidfIndexCache(ttl_seconds=ttl)


# --- Application wiring -----------------------------------------------------------------


def test_each_application_has_its_own_cache_with_the_configured_ttl(
    isolated_env: pytest.MonkeyPatch,
) -> None:
    default = main.create_app(app_settings())
    other = main.create_app(app_settings())
    configured = main.create_app(
        app_settings().model_copy(update={"recommendation_index_ttl_seconds": 60})
    )

    assert isinstance(default.state.tfidf_index_cache, TfidfIndexCache)
    assert default.state.tfidf_index_cache.ttl_seconds == 300
    assert other.state.tfidf_index_cache is not default.state.tfidf_index_cache
    assert configured.state.tfidf_index_cache.ttl_seconds == 60
