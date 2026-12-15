"""Deterministic HTML extraction: tables, forms, JSON-LD, links, title.

Stdlib-only (`html.parser`) so extraction is identical on every machine and
fully testable offline — no browser needed to parse a saved page.
"""

from __future__ import annotations

import json
import re
from html.parser import HTMLParser
from urllib.parse import urljoin

import pandas as pd


class _PageParser(HTMLParser):
    def __init__(self, base_url: str = ""):
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.title = ""
        self._in_title = False
        self.tables: list[list[dict]] = []
        self._table: list[list[dict]] | None = None
        self._row: list[dict] | None = None
        self._cell: dict | None = None
        self.forms: list[dict] = []
        self._form: dict | None = None
        self.json_ld: list = []
        self._script_buf: list[str] | None = None
        self.links: list[dict] = []

    # -- tag handlers ------------------------------------------------------
    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        if tag == "title":
            self._in_title = True
        elif tag == "table":
            self._table = []
        elif tag == "tr" and self._table is not None:
            self._row = []
        elif tag in {"th", "td"} and self._row is not None:
            self._cell = {"text": "", "header": tag == "th"}
            self._row.append(self._cell)
        elif tag == "form":
            self._form = {
                "action": urljoin(self.base_url, attr.get("action", "")) if self.base_url else attr.get("action", ""),
                "method": (attr.get("method") or "get").upper(),
                "fields": [],
            }
        elif tag == "input" and self._form is not None:
            self._form["fields"].append({
                "name": attr.get("name", ""),
                "type": attr.get("type", "text"),
                "value": attr.get("value", ""),
                "placeholder": attr.get("placeholder", ""),
            })
        elif tag == "textarea" and self._form is not None:
            self._form["fields"].append({
                "name": attr.get("name", ""), "type": "textarea",
                "value": "", "placeholder": attr.get("placeholder", ""),
            })
        elif tag == "select" and self._form is not None:
            self._form["fields"].append({
                "name": attr.get("name", ""), "type": "select",
                "value": "", "placeholder": "",
            })
        elif tag == "script" and (attr.get("type") or "").lower() == "application/ld+json":
            self._script_buf = []
        elif tag == "a" and attr.get("href"):
            self.links.append({
                "href": urljoin(self.base_url, attr["href"]) if self.base_url else attr["href"],
                "text": "",
            })

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        elif tag == "table" and self._table is not None:
            self.tables.append(self._table)
            self._table = None
            self._row = None
        elif tag == "tr" and self._table is not None and self._row is not None:
            self._table.append([c for c in self._row])
            self._row = None
        elif tag in {"th", "td"}:
            self._cell = None
        elif tag == "form" and self._form is not None:
            self.forms.append(self._form)
            self._form = None
        elif tag == "script" and self._script_buf is not None:
            raw = "".join(self._script_buf).strip()
            self._script_buf = None
            if raw:
                try:
                    self.json_ld.append(json.loads(raw))
                except json.JSONDecodeError:
                    pass  # deterministic: malformed JSON-LD is skipped, not fatal

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        if self._cell is not None:
            self._cell["text"] += data
        elif self._script_buf is not None:
            self._script_buf.append(data)
        if self.links and data.strip():
            # Attach visible text to the most recent anchor without text yet.
            for link in reversed(self.links):
                if not link["text"]:
                    link["text"] = re.sub(r"\s+", " ", data).strip()
                    break


def _clean_cell(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def parse_page(html: str, base_url: str = "") -> dict:
    """Parse raw HTML into {title, tables, forms, json_ld, links}."""
    parser = _PageParser(base_url)
    parser.feed(html or "")
    parser.close()

    tables = []
    for table in parser.tables:
        rows = [
            [
                {"text": _clean_cell(cell["text"]), "header": bool(cell["header"])}
                for cell in row
            ]
            for row in table
        ]
        if rows:
            tables.append(rows)

    return {
        "title": re.sub(r"\s+", " ", parser.title).strip(),
        "tables": tables,
        "forms": parser.forms,
        "json_ld": parser.json_ld,
        "links": parser.links,
    }


def table_to_dataframe(table: list[dict]) -> pd.DataFrame:
    """Convert an extracted table (list of rows) to a DataFrame.

    If the first row is all-header cells it becomes the column header;
    otherwise columns are `col_0, col_1, ...`.
    """
    if not table:
        return pd.DataFrame()
    texts = [[cell["text"] for cell in row] for row in table]
    width = max((len(r) for r in texts), default=0)
    texts = [r + [""] * (width - len(r)) for r in texts]
    if table[0] and all(cell["header"] for cell in table[0]):
        return pd.DataFrame(texts[1:], columns=texts[0])
    return pd.DataFrame(texts, columns=[f"col_{i}" for i in range(width)])


def extract_tables(html: str, base_url: str = "") -> list[pd.DataFrame]:
    parsed = parse_page(html, base_url)
    return [table_to_dataframe(t) for t in parsed["tables"]]


def extract_all(html: str, base_url: str = "", kinds: str = "all") -> dict:
    """Extract the requested sections: tables/forms/json_ld/links/title/all."""
    parsed = parse_page(html, base_url)
    if kinds == "all":
        return {
            "title": parsed["title"],
            "tables": [
                [[cell["text"] for cell in row] for row in table]
                for table in parsed["tables"]
            ],
            "forms": parsed["forms"],
            "json_ld": parsed["json_ld"],
            "links": parsed["links"],
        }
    selected = [k.strip() for k in kinds.split(",") if k.strip()]
    result = {k: parsed.get(k, []) for k in selected}
    if "tables" in result:
        # Same shape as kinds="all": rows of plain strings, not cell dicts.
        result["tables"] = [
            [[cell["text"] for cell in row] for row in table]
            for table in parsed["tables"]
        ]
    return result


def extract_tables_as_records(html: str, base_url: str = "") -> list[dict]:
    """All tables flattened to records with a `table_index` provenance column."""
    records: list[dict] = []
    for idx, frame in enumerate(extract_tables(html, base_url)):
        for record in frame.to_dict(orient="records"):
            records.append({"table_index": idx, **record})
    return records
