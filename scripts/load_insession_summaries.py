"""One-off: store the in-session drafts for the 11 live circulars (29 Dec 2026) as AI drafts pending approval.
Each draft goes through analyzer.finalize(), the same verification used for API output.
Usage: python scripts/load_insession_summaries.py data_review/insession_summaries_2026-12-29.json"""
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import db as m  # noqa: E402
from app.analyzer import AnalysisInput, finalize  # noqa: E402

KEY_TO_ID = {"Acad-88/2026": 1, "Acad-87/2026": 2, "Acad-86/2026": 3, "Acad-85/2026": 4,
             "CBSE/COORD/Shortage-Attend./2026—2027": 5, "CBSE/Coord/Sports/2026-2027": 6,
             "CBSE/Coord/Practical/2026-27": 7, "Exam-2026-12-07-registration": 8, "CBSE/COORD/CWSN-CAMC/2027": 9,
             "17/2026": 10, "16/2026": 11}


def pages_of(text):
    parts = re.split(r"\[\[PAGE \d+\]\]\n?", text or "")
    return [p.strip() for p in parts[1:]]


def main(path):
    data = json.loads(Path(path).read_text())
    m.init_db()
    with m.SessionLocal() as db:
        for key, content in data.items():
            if key.startswith("_"):
                continue
            c = db.get(m.Circular, KEY_TO_ID[key])
            v = c.latest_version
            lst = c.listings[0]
            ocr = [int(x) for x in re.findall(r"\d+", (v.extraction_method or ""))] if False else []
            if "ocr" in (v.extraction_method or ""):
                # pages with almost no native text were OCR'd during extraction
                import pdfplumber
                with pdfplumber.open(v.file_path) as pdf:
                    ocr = [i + 1 for i, p in enumerate(pdf.pages) if len((p.extract_text() or "").strip()) < 40
                           and (i + 1) not in (v.unreadable_pages or [])]
            inp = AnalysisInput(listing_title=lst.raw_title, listing_date=lst.raw_date,
                                listing_number=c.circular_number if c.primary_source == "affiliation" else None,
                                source_name=c.primary_source, source_url=lst.page_url, pdf_url=v.pdf_url, pdf_bytes=None,
                                text=v.extracted_text, pages=pages_of(v.extracted_text), unreadable_pages=v.unreadable_pages or [],
                                is_scanned=v.is_scanned, ocr_pages=ocr)
            res = finalize(dict(content), inp, "ai_insession", "claude-opus-5-5 (in-session, no API call)")
            sm = m.Summary(circular_id=c.id, document_version_id=v.id, revision_no=len(c.summaries) + 1, content=res.content,
                           review_flags=res.flags, source="ai_insession", model="claude-opus-5-5 (in-session, no API call)",
                           created_by="claude-insession")
            db.add(sm)
            c.summaries.append(sm)
            c.title = content["title"]
            c.needs_review = bool(res.flags)
            m.audit(db, "insession_draft_loaded", c.id, actor="claude-insession", revision=sm.revision_no)
            unverified = [d["date"] for d in res.content["deadlines"] if d.get("verified") is not True]
            print(f"#{c.id} {key}: rev {sm.revision_no}, {len(res.content['deadlines'])} deadlines, unverified={unverified}, flags={len(res.flags)}")
        db.commit()


if __name__ == "__main__":
    main(sys.argv[1])
