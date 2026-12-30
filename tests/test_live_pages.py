"""Parser regression tests on the real CBSE listing pages as captured on 2026-12-29 (unmodified copies)."""
from pathlib import Path

from app.sources import SOURCES, parse_listing

FX = Path(__file__).parent / "fixtures"


def _items(key):
    html = (FX / f"live_{key}_2026-12-29.html").read_text(encoding="utf-8", errors="replace")
    return parse_listing(html, SOURCES[key])


def test_academic_page():
    items = _items("academic")
    en = [i for i in items if i.language == "en"]
    first = en[0]
    assert first.circular_number == "Acad-88/2026"
    assert first.title.startswith("Submission of details of Art-Integrated Project at KALASETU Portal")
    assert first.url == "https://cbseacademic.nic.in/web_material/Circulars/2026/88_Circular_2026.pdf"
    assert first.month_hint == "2026-12" and first.raw_date is None  # the page shows only the month
    hi = [i for i in items if i.circular_number == "Acad-88/2026" and i.language == "hi"]
    assert hi and hi[0].url.endswith("88_Circular_2026_hi.pdf")
    assert all(i.url.lower().endswith(".pdf") for i in items)
    assert not any(i.circular_number and i.circular_number.isdigit() for i in items)  # Notifications table skipped


def test_examination_page():
    items = _items("examination")
    row = next(i for i in items if i.url.endswith("Online_Portal_Facilities_CWSN_04122026.pdf"))
    assert row.raw_date == "04/12/2026" and row.issue_date.isoformat() == "2026-12-04"
    assert row.title.startswith("Online portal for aviling exemptions/facilities by CWSN students")  # CBSE's own spelling
    assert row.url == "https://www.cbse.gov.in/cbsenew/documents/Online_Portal_Facilities_CWSN_04122026.pdf"
    assert all(i.raw_date for i in items)


def test_saras_page():
    items = _items("affiliation")
    assert len(items) == 17  # 'Website Policy' link is not a circular
    top = items[0]
    assert top.circular_number == "17/2026" and top.issue_date.isoformat() == "2026-12-08"
    assert top.title.startswith("Introduction of “Open House Affiliation Meeting (OHAM)”")
    assert top.url == "https://saras.cbse.gov.in/saras/Circulars/Circular17_2026639323302003946914.pdf"
