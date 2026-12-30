# Monthly AI cost estimate (29 Dec 2026)

**Status:** this is an estimate. No API key was set, so no real API call was made. The token counts below are worked out from the real text and page counts of the 11 live circulars. Run `count_tokens` once a key exists to replace them with measured figures.

## Prices (Claude API, checked 29 Dec 2026 on platform.claude.com pricing page)
| Model | Input / 1M tokens | Output / 1M tokens |
|---|---|---|
| Claude Opus 5.6 (default; needs 30-day data retention) | $4.00 | $20.00 |
| Claude Sonnet 5.6 | $2.00 | $10.00 |
| Claude Haiku 5.5 (prompts up to 100k) | $0.10 | $0.50 |

The Batch API takes 50% off every price.

## How tokens were counted
- **Text pages:** characters ÷ 3.2. That divisor is deliberately pessimistic for the 5.x tokenizer.
- **Fixed overhead per call:** system prompt plus JSON schema, 4,539 characters, which comes to about 1,620 tokens.
- **Scanned pages:** in `LLM_SEND_PDF=auto`, only the scanned pages are sent as a PDF subset. Each page is charged at the image cap of 1,568 tokens, on top of its OCR text.
- **Output:** 3,000 tokens per circular (medium-effort thinking plus the JSON). The realistic range is 2,000 to 6,000.

## The 11 live circulars
| # | Circular | Input tokens (est.) |
|---|---|---|
| 1 | Acad-88/2026 | 3,392 |
| 2 | Acad-87/2026 | 5,581 |
| 3 | Acad-86/2026 | 3,570 |
| 4 | Acad-85/2026 | 18,288 |
| 5 | Attendance (Exam) | 17,386 |
| 6 | Sports provisions (Exam) | 26,464 |
| 7 | Practicals (Exam) | 42,564 |
| 8 | Registration IX/XI (Exam) | 6,303 |
| 9 | CWSN (Exam) | 24,478 |
| 10 | SARAS 17/2026 | 3,735 |
| 11 | SARAS 16/2026 | 6,801 |

The average is 14,415 input tokens per circular. Scanned Examination circulars cost about 5 times as much as the text-based Academic ones.

## Volume
- **2026 total from the live listing pages:** 84 Academic, 88 Examination and 17 SARAS circulars, about 15.75 a month.
- **Base case:** 20 a month, which adds 20% for revised circulars and re-drafts.
- **Heavy case:** 40 a month, covering exam season and frequent re-analysis.

## Monthly cost
| Model | Per circular | 20 / month | 20 / month, Batch | 40 / month |
|---|---|---|---|---|
| Claude Opus 5.6 | $0.118 | $2.35 | $1.18 | $4.71 |
| Claude Sonnet 5.6 | $0.059 | $1.18 | $0.59 | $2.35 |
| Claude Haiku 5.5 | $0.003 | $0.06 | $0.03 | $0.12 |

Running the 11 circulars once would cost $1.29 on Opus, $0.65 on Sonnet and $0.03 on Haiku. If output runs at 6,000 tokens, Opus at 20 a month comes to about $3.55.

## What moves the number
1. **Scanned pages** are the main cost driver. Auto mode sends only those pages as images, and text pages go as text.
2. **The Batch API** (50% off) suits the twice-daily schedule, because nothing needs an answer within seconds.
3. **Re-analysis clicks.** Each one costs one more call.
4. **Model choice.** Haiku is cheap, but it has not been checked on these scanned Hindi and English circulars. Compare it against the same 11 circulars before choosing it.
