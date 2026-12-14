"""Offline fixtures: a 2026 sample page and deterministic fake fetchers."""

import pytest

SAMPLE_HTML = """<!DOCTYPE html>
<html><head><title>ACME Catalog 2026-02-14</title>
<script type="application/ld+json">
{"@context":"https://schema.org","@type":"ItemList","dateModified":"2026-02-14"}
</script></head><body>
<table>
<tr><th>Product</th><th>SKU</th><th>Price</th></tr>
<tr><td>Sony XM5</td><td>SON-1</td><td>349.99</td></tr>
<tr><td>AirPods Pro</td><td>APL-2</td><td>249.00</td></tr>
</table>
<table>
<tr><td>loose</td><td>cells</td></tr>
</table>
<form action="/search" method="post">
<input name="q" type="search" placeholder="Search">
<input name="token" type="hidden" value="abc">
<textarea name="notes" placeholder="Notes"></textarea>
</form>
<a href="/items/1">Item 1</a>
<a href="https://example.com/deals">Deals</a>
</body></html>
"""


@pytest.fixture
def sample_html() -> str:
    return SAMPLE_HTML


@pytest.fixture
def ok_fetcher():
    def fetch(url, headers, timeout):
        return SAMPLE_HTML
    return fetch


@pytest.fixture
def sleeper():
    delays: list[float] = []
    return delays, delays.append
