import pytest

from delta.extract import ExtractError, extract_text

PAGE_A = """<!doctype html>
<html><head>
<title>Shop</title>
<style>.a{color:red}.b{color:blue}</style>
<script>window.__BUILD="abc123";</script>
</head><body>
<!-- build 2026-10-01 -->
<div class="x1"><h1>Laptop</h1><p>Price: <span class="price">1&nbsp;299 kr</span></p></div>
<ul><li>Fast</li><li>Light</li></ul>
</body></html>"""

# Same visible content: CSS reordered, different script, comment, class names, attribute order, whitespace.
PAGE_B = """<!doctype html>
<html><head>
<title>Shop</title>
<style>.b{color:blue}
.a{color:red}</style>
<script>window.__BUILD="zz9";</script>
<link rel="stylesheet" href="/app.4f3a.css">
</head><body>
<!-- build 2026-10-02 --><!-- another comment -->
<div class="q7 x9" data-v-91ab>
  <h1>Laptop</h1>
  <p>Price:   <span class="price" id="p">1 299 kr</span></p>
</div>
<ul>
  <li>Fast</li>
  <li>Light</li>
</ul>
<script type="application/ld+json">{"price": 1299}</script>
</body></html>"""


def test_build_noise_does_not_change_text():
    assert extract_text(PAGE_A) == extract_text(PAGE_B)


def test_whole_page_text_shape():
    assert extract_text(PAGE_A) == "Laptop\nPrice: 1 299 kr\nFast\nLight"


def test_selector():
    assert extract_text(PAGE_A, ".price") == "1 299 kr"


def test_selector_multiple_matches_joined_by_newline():
    assert extract_text(PAGE_A, "li") == "Fast\nLight"


def test_selector_no_match_is_error():
    with pytest.raises(ExtractError, match="matched no elements"):
        extract_text(PAGE_A, ".nope")


def test_selector_matching_empty_element_is_error():
    with pytest.raises(ExtractError, match="no visible text"):
        extract_text("<div class=p><script>x</script></div>", ".p")


def test_empty_page_is_error_with_render_hint():
    with pytest.raises(ExtractError, match="render: true"):
        extract_text("<html><body><div id=root></div><script>app()</script></body></html>")


def test_hidden_elements_removed():
    html = """<body><p>Visible</p><p hidden>h1</p><p style="display: none">h2</p>
    <div style="visibility:hidden">h3</div><span aria-hidden="true">h4</span>
    <input type="hidden" value="tok"><noscript>enable js</noscript><template><p>t</p></template></body>"""
    assert extract_text(html) == "Visible"


def test_inline_elements_do_not_split_words():
    assert extract_text("<p>Pri<b>ce</b>: <em>10</em> kr</p>") == "Price: 10 kr"


def test_br_and_table_cells():
    html = "<table><tr><th>A</th><th>B</th></tr><tr><td>1</td><td>2</td></tr></table><p>x<br>y</p>"
    assert extract_text(html) == "A B\n1 2\nx\ny"


def test_zero_width_and_unicode_whitespace_normalized():
    assert extract_text("<p>12​3 kr  </p>") == "123 kr"


def test_bytes_with_meta_charset():
    html = '<html><head><meta charset="iso-8859-1"></head><body><p>Bl\xe5b\xe6r</p></body></html>'.encode("latin-1")
    assert extract_text(html) == "Blåbær"


def test_selected_inline_element_inside_head_is_ok():
    assert extract_text(PAGE_A, "title") == "Shop"
