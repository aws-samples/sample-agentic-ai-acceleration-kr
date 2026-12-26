import pytest

from services.gateway_tool_catalog import CatalogUnavailable, GatewayToolCatalog


def _fetcher(*results):
    calls = iter(results)

    def fetch():
        v = next(calls)
        if isinstance(v, Exception):
            raise v
        return v
    return fetch


def test_catalog_serves_last_good_and_raises_without_history():
    cat = GatewayToolCatalog(_fetcher(["a"], RuntimeError("down")), clock=lambda: 0)
    assert cat.names() == ["a"] and cat.names(fresh=True) == ["a"]
    with pytest.raises(CatalogUnavailable):
        GatewayToolCatalog(_fetcher(RuntimeError("x"))).names()


def test_cache_holds_until_ttl():
    now, n = [0], [0]

    def fetch():
        n[0] += 1
        return [f"t{n[0]}"]
    cat = GatewayToolCatalog(fetch, clock=lambda: now[0], ttl_seconds=300)
    assert cat.names() == ["t1"] and cat.names() == ["t1"]
    now[0] = 301
    assert cat.names() == ["t2"]
    assert cat.names(fresh=True) == ["t3"]


def test_known():
    cat = GatewayToolCatalog(lambda: ["a", "b"])
    assert cat.known("a") and not cat.known("z")


def test_names_returns_a_copy():
    cat = GatewayToolCatalog(lambda: ["a"])
    cat.names().append("x")
    assert cat.names() == ["a"]
