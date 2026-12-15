"""Regression: _format_xlsx measured every column width from column A
(iter_rows without min_col=idx), so widths never reflected own content."""

from openpyxl import load_workbook

from n8n_bridge.job_store import JobStore

LONG_HTML = """
<html><head><title>Catalog 2026-02-14</title></head><body>
<table>
<tr><th>Product</th><th>Price</th></tr>
<tr><td>An Extremely Long Product Name For Width Testing Purposes 2026</td><td>9.99</td></tr>
</table>
</body></html>
"""


def test_exported_table_widths_reflect_own_columns(tmp_path):
    with JobStore(tmp_path / "jobs.db") as store:
        job, _ = store.enqueue({
            "job_id": "width-job-2026",
            "name": "width-check",
            "url": "https://example.com/catalog",
            "extract": "tables",
        })
        store.process_job(job["job_id"], fetcher=lambda u, h, t: LONG_HTML)
        out = store.export_job_report(job["job_id"], tmp_path / "report.xlsx")

    wb = load_workbook(out)
    ws = wb["Table_1"]
    headers = {cell.value: cell.column_letter for cell in ws[1]}
    product_width = ws.column_dimensions[headers["Product"]].width
    price_width = ws.column_dimensions[headers["Price"]].width
    assert product_width is not None and price_width is not None
    assert product_width > price_width
