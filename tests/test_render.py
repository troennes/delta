import pytest

from delta.config import Target
from delta.extract import extract_text
from delta.fetch import FetchError, fetch

playwright = pytest.importorskip("playwright.sync_api")


@pytest.fixture(scope="module", autouse=True)
def chromium_available():
    try:
        with playwright.sync_playwright() as p:
            p.chromium.launch(headless=True).close()
    except Exception as e:  # browser not downloaded
        pytest.skip(f"chromium not available: {e}")


JS_PAGE = """<html><body><div id="root"></div><script>
fetch('/data').then(r => r.text()).then(t => {
  document.getElementById('root').innerHTML = '<h1>Widget</h1><span class="price">' + t + '</span>';
});
</script></body></html>"""


def test_render_fetches_js_content(server):
    server.set("/", JS_PAGE)
    server.set("/data", "499 kr")
    t = Target(name="js", url=server.url("/"), selector=".price", render=True, timeout=20)
    result = fetch(t, "test-agent")
    assert result.method == "browser" and result.status == 200
    assert extract_text(result.html, t.selector) == "499 kr"
    # Plain HTTP sees only the empty shell.
    t.render = False
    with pytest.raises(Exception, match="no elements"):
        extract_text(fetch(t, "ua").html, t.selector)


def test_render_http_error(server):
    t = Target(name="js", url=server.url("/missing"), render=True, timeout=20)
    with pytest.raises(FetchError, match="HTTP 404"):
        fetch(t, "ua")


def test_render_connection_refused():
    t = Target(name="js", url="http://127.0.0.1:1/", render=True, timeout=10)
    with pytest.raises(FetchError, match="browser failed"):
        fetch(t, "ua")
