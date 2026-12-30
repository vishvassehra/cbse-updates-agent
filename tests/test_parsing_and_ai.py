"""Listing parser, text helpers and the AI provider (with a fake Claude client)."""
import json
from types import SimpleNamespace

import pytest

from app.analyzer import AnalysisInput, analyze, finalize, set_client_factory
from app.sources import Source, parse_listing
from app.textutil import detect_change_type, find_circular_number, normalize_circular_number, parse_date


def test_parse_listing_handles_table_rows_and_relative_links():
    html = """<table><tr><td>1</td><td>Acad-12/2026</td>
    <td><a href="/web_material/Circulars/2026/12_Circular_2026.pdf">Guidelines for internal assessment</a></td><td>05/12/2026</td></tr>
    <tr><td>2</td><td><a href="../files/hindi.pdf">आंतरिक मूल्यांकन हेतु दिशानिर्देश</a></td><td>05-12-2026</td></tr>
    <tr><td><a href="page.html">not a document</a></td></tr></table>"""
    src = Source("academic", "x", "https://cbseacademic.nic.in/circulars.html", "Academic")
    items = parse_listing(html, src)
    assert len(items) == 2
    assert items[0].url == "https://cbseacademic.nic.in/web_material/Circulars/2026/12_Circular_2026.pdf"
    assert items[0].circular_number == "Acad-12/2026"
    assert items[0].issue_date.isoformat() == "2026-12-05"
    assert items[1].language == "hi"


def test_text_helpers():
    assert parse_date("Dated: 15.01.2027").isoformat() == "2027-01-15"
    assert parse_date("on 3rd February, 2027").isoformat() == "2027-02-03"
    assert normalize_circular_number("Acad - 45 / 2026") == "ACAD-45/2026"
    assert find_circular_number("No. CBSE/Acad/JS/2026/1234 dated") .startswith("CBSE/Acad")
    assert find_circular_number("CBSE/Coord/Sports/2026-2027/ 09/12/2026.\nTo") == "CBSE/Coord/Sports/2026-2027"
    assert find_circular_number("CBSE/COORD/Shortage-Attend./2026—2027 Dated: 09 December 2026") == "CBSE/COORD/Shortage-Attend./2026—2027"
    assert find_circular_number("Circular No.17/2026") == "17/2026"
    assert detect_change_type("Corrigendum to circular") == "corrigendum"
    assert detect_change_type("Extension of last date for LOC") == "extension"
    assert detect_change_type("Guidelines for practical exams") == "new"


@pytest.fixture(autouse=True)
def ai_env(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "auto")
    monkeypatch.setenv("SECRET_KEY", "x" * 48)
    from app.config import reset_settings
    reset_settings()
    yield
    reset_settings()


def _inp(text_pages):
    return AnalysisInput(listing_title="Test", listing_date="01.12.2026", listing_number="Acad-1/2026",
                         source_name="s", source_url="u", pdf_url="https://cbseacademic.nic.in/x.pdf", pdf_bytes=b"%PDF-1.4",
                         text="\n".join(f"[[PAGE {i+1}]]\n{p}" for i, p in enumerate(text_pages)), pages=text_pages,
                         unreadable_pages=[], is_scanned=False)


GOOD = {
    "is_relevant_to_schools": True, "relevance_reason": "", "title": "Test circular", "circular_number": "Acad-1/2026",
    "issue_date": "2026-12-01", "category": "Examination", "summary": "Schools must submit forms.",
    "highlights": ["a"], "applicable_classes": ["Class X"], "academic_session": "2026-27", "applicability": "All",
    "action_required": "Submit forms", "priority": "Important", "page_references": [], "review_flags": [],
    "deadlines": [
        {"date": "2026-12-20", "date_type": "submission_deadline", "description": "Forms",
         "source_quote": "last date for submission is 20.12.2026", "page": 1},
        {"date": "2027-01-05", "date_type": "other", "description": "Invented", "source_quote": "results by 5 Jan", "page": 1},
    ],
}
PAGES = ["Circular No.: Acad-1/2026 Dated: 01.12.2026\nThe last date for submission is 20.12.2026."]


class FakeClient:
    def __init__(self, payload, stop="end_turn"):
        self.calls = []
        outer = self

        class _M:
            def create(self, **kw):
                outer.calls.append(kw)
                return SimpleNamespace(stop_reason=stop, model="claude-opus-5-6",
                                       content=[SimpleNamespace(type="text", text=json.dumps(payload))])
        self.messages = _M()
        self.beta = SimpleNamespace(messages=_M())


def test_ai_result_is_verified_and_invented_deadline_flagged(monkeypatch):
    monkeypatch.setenv("LLM_SEND_PDF", "true")
    from app.config import reset_settings
    reset_settings()
    fake = FakeClient(GOOD)
    set_client_factory(lambda: fake)
    try:
        res = analyze(_inp(PAGES))
    finally:
        set_client_factory(None)
    assert res.source == "ai"
    dls = {d["date"]: d for d in res.content["deadlines"]}
    assert dls["2026-12-20"]["verified"] is True
    assert dls["2027-01-05"]["verified"] is False
    assert any("2027-01-05" in f["issue"] for f in res.flags)
    call = fake.calls[0]
    blocks = call["messages"][0]["content"]
    assert blocks[0]["type"] == "document"  # Claude reads the PDF itself (scanned pages, annexures)
    assert "<document_text>" in blocks[1]["text"]
    assert "untrusted DATA" in call["system"]
    assert call["output_config"]["format"]["type"] == "json_schema"


def test_ai_refusal_falls_back_to_rules_with_flag():
    set_client_factory(lambda: FakeClient(GOOD, stop="refusal"))
    try:
        res = analyze(_inp(PAGES))
    finally:
        set_client_factory(None)
    assert res.source == "rules"
    assert any(f["field"] == "ai" for f in res.flags)


def test_conflicting_dates_and_numbers_are_flagged():
    content = dict(GOOD, circular_number="Acad-2/2026", issue_date="2026-11-30",
                   deadlines=[{"date": "2026-12-20", "date_type": "submission_deadline", "description": "a",
                               "source_quote": "last date for submission is 20.12.2026", "page": 1},
                              {"date": "2026-12-22", "date_type": "submission_deadline", "description": "b",
                               "source_quote": "x", "page": 1}])
    res = finalize(content, _inp(PAGES), "ai", None)
    issues = " ".join(f["issue"] for f in res.flags)
    assert "Listing page shows 'Acad-1/2026'" in issues
    assert "differs from the document date" in issues
    assert "More than one date of type 'submission_deadline'" in issues


def test_send_pdf_auto_only_for_scanned(monkeypatch):
    monkeypatch.setenv("LLM_SEND_PDF", "auto")
    from app.config import reset_settings
    reset_settings()
    fake = FakeClient(GOOD)
    set_client_factory(lambda: fake)
    try:
        analyze(_inp(PAGES))  # text PDF: no document block, cheaper
        inp = _inp(PAGES)
        inp.ocr_pages = [1]
        analyze(inp)  # scanned page: Claude gets the PDF itself
    finally:
        set_client_factory(None)
    assert fake.calls[0]["messages"][0]["content"][0]["type"] == "text"
    assert fake.calls[1]["messages"][0]["content"][0]["type"] == "document"


def test_api_key_from_secret_file_and_never_shown(tmp_path, monkeypatch):
    secret = "sk-ant-test-SECRET-value-123"
    f = tmp_path / "key"
    f.write_text(secret + "\n")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY_FILE", str(f))
    from app.config import reset_settings
    from app.analyzer import provider_name
    s = reset_settings()
    assert s.anthropic_api_key == secret
    assert provider_name() == "anthropic"
    monkeypatch.setenv("ANTHROPIC_API_KEY_FILE", str(tmp_path / "missing"))
    reset_settings()
    assert provider_name() == "rules"  # AI stays off without a key
