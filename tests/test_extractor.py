"""Deterministic HTML extraction (stdlib parser, fully offline)."""

from n8n_bridge.extractor import (
    extract_all,
    extract_tables,
    extract_tables_as_records,
    parse_page,
    table_to_dataframe,
)


def test_parse_title_tables_forms_jsonld_links(sample_html):
    page = parse_page(sample_html, base_url="https://example.com/catalog")
    assert page["title"] == "ACME Catalog 2026-02-14"
    assert len(page["tables"]) == 2
    assert page["forms"][0]["method"] == "POST"
    assert page["forms"][0]["action"] == "https://example.com/search"
    assert [f["name"] for f in page["forms"][0]["fields"]] == ["q", "token", "notes"]
    assert page["json_ld"][0]["dateModified"] == "2026-02-14"
    assert page["links"][0]["href"] == "https://example.com/items/1"
    assert page["links"][0]["text"] == "Item 1"


def test_table_to_dataframe_with_header(sample_html):
    frames = extract_tables(sample_html)
    products = frames[0]
    assert list(products.columns) == ["Product", "SKU", "Price"]
    assert products.iloc[0]["SKU"] == "SON-1"
    loose = frames[1]
    assert list(loose.columns) == ["col_0", "col_1"]
    assert loose.iloc[0]["col_0"] == "loose"


def test_table_to_dataframe_pads_ragged_rows():
    table = [
        [{"text": "a", "header": True}, {"text": "b", "header": True}],
        [{"text": "1", "header": False}],
    ]
    frame = table_to_dataframe(table)
    assert list(frame.columns) == ["a", "b"]
    assert frame.iloc[0]["b"] == ""


def test_extract_all_kinds_and_records(sample_html):
    everything = extract_all(sample_html, kinds="all")
    assert everything["title"].startswith("ACME")
    assert len(everything["tables"]) == 2
    only_tables = extract_all(sample_html, kinds="tables")
    assert set(only_tables) == {"tables"}
    records = extract_tables_as_records(sample_html)
    assert records[0]["table_index"] == 0
    assert records[0]["Product"] == "Sony XM5"
    assert any(r["table_index"] == 1 for r in records)


def test_malformed_inputs_never_raise():
    assert parse_page("")["tables"] == []
    assert parse_page("<table><tr><td>unclosed")["tables"] == []
    bad = '<script type="application/ld+json">{not json</script>'
    assert parse_page(bad)["json_ld"] == []
