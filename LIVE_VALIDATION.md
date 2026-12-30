# Live CBSE validation – 29 Dec 2026

Run from the Claude cloud session after cbseacademic.nic.in, cbse.gov.in, www.cbse.gov.in and
saras.cbse.gov.in were allowed in its network settings. No India-region server, no AI key,
email in test mode, publication mocked. Synthetic fixtures were **not** used.

## 1. Access

| Source | Listing page | Linked PDFs | Notes |
|---|---|---|---|
| Academic – cbseacademic.nic.in/circulars.html | HTTP 200, 113 KB HTML | HTTP 200, `application/pdf` | Shows month only, no day; Hindi PDF beside each English one; a second "Notifications" table (Skill Education) is skipped |
| Examination – www.cbse.gov.in/cbsenew/examination_circular.html | HTTP 200, ~290 KB HTML | HTTP 200, `application/pdf` (3.2 MB) | All 5 recent PDFs are scanned images with no text layer; listing has dates but no circular numbers |
| Affiliation – saras.cbse.gov.in/saras/Home/Circulars | HTTP 200, 18 KB HTML (server-rendered, no JavaScript needed) | HTTP 200, `application/pdf` | Link text carries number, date and subject |

Before the domains were allowed, every request was refused by this sandbox's egress proxy
(`CONNECT tunnel failed, response 403`, "this session's network settings don't allow this host").
That was a sandbox restriction, not CBSE blocking. After allowing them, no CBSE site refused,
throttled or challenged the requests. Two fetches of the Examination page a few minutes apart
returned different lists (667 vs 671 document links), so the site may serve from more than one
cache; the twice-daily schedule absorbs that.

## 2. Last 30 days loaded (cutoff 29 Nov 2026)

| Source | Links on page | Loaded | Skipped as older (after reading the PDF date) | Hindi copies linked |
|---|---|---|---|---|
| Academic | 138 | 4 (Acad-85 to Acad-88/2026) | 13 | 1 |
| Examination | 671 | 5 | 0 | 0 |
| Affiliation | 17 | 2 (16/2026, 17/2026) | 0 | 0 |

One consolidated approval email (test mode): "CBSE Updates | 11 New Circulars Pending Approval".
A second run created **0** new records, **0** new versions and **no** email.

## 3. Accuracy (checked by reading the PDF headers)

* **Titles:** all 11 match the listing pages. The Examination listing spells "aviling"; the PDF says "availing".
* **Dates:** all 11 issue dates match the date printed on the PDF. Four Examination circulars
  carry a different date on the listing page than in the PDF (e.g. listing 10/12/2026, PDF
  "Dated: 09 December 2026"); each is flagged for review.
* **PDF URLs:** all 11 open the official PDF on the same host.
* **Circular numbers:** Academic and SARAS numbers are exact. Examination numbers come from OCR:
  3 exact, 1 with OCR noise ("CBSE/Coord/Practical/2026-27 / 16/9"), 1 unreadable (flagged).
* **Deadlines found by text rules (no AI)**, each checked against the PDF wording:
  Acad-88: 1–31 Jan 2027 KALASETU submission window; Acad-86: extended to 14 Jan 2027;
  SARAS 17/2026: registration 8–15 Dec 2026, inaugural session 22 Dec 2026;
  CWSN portal (Exam): open till 18 Dec 2026; Practical exams SOP: 1 Jan–13 Feb 2027;
  Sports provisions: 31 Dec 2026 and 15 Jan 2027 (from OCR, flagged to confirm).
  The rules do not catch every date (e.g. event dates written only in a title), and not every
  page of all 11 PDFs was read by hand to rule out misses.
* **Duplicates:** Hindi copy of Acad-88 linked to the English record, not a second record;
  re-run produced no duplicates; a re-uploaded file with identical text is not treated as a revision.

## 4. Changes made from the live pages

* Page-specific readers for each source (generic reader kept as fallback if a layout changes).
* Month-only Academic rows: read the PDF's own "Date:" line; older PDFs are remembered and not downloaded again.
* Free offline OCR (Tesseract) for scanned PDFs, needed for the Examination circulars.
* Issue date taken from the PDF header, with a flag when the listing page disagrees.
* SARAS numbers like 17/2026 are kept per source so they can't collide with other units' numbers.
* Real listing pages saved as regression fixtures (`tests/fixtures/live_*_2026-12-29.html`).

## 5. Recommendation

Direct fetching works from this cloud environment, so no special hosting is needed to ingest.
The simplest lawful option is any small server or PaaS that can install Tesseract (see Dockerfile),
fetching only the public listing pages twice a day. Keep an India-region server as the fallback only
if CBSE later starts refusing these requests. AI stays optional: without a key you get the
metadata, OCR text, rule-found dates and the approval workflow; with a key, Claude writes the summary.
