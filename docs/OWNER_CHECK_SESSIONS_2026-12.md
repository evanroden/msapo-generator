# December owner acceptance — one ordered session

Refs [#270](https://github.com/evanroden/msapo-generator/issues/270) and [#1083](https://github.com/evanroden/msapo-generator/issues/1083). Prepared 29 November 2026 against `9024206fbf0d45be012093b87c117ab4c79ba5c7`. **Instructions, not acceptance or closure.** First answer only genuinely outstanding decisions, then execute P01–P22 in strict order. Grouped follow-up checks come afterward; reuse the same draft, downloads and devices rather than repeat work. Each numbered check is a short observation (roughly 2–5 minutes of active review; import/export waits and full authentic journeys are additional). If a code gate, hardware or private file is unavailable, mark BLOCKED and continue; never call partial coverage a pass.

Evidence boundary: only CO15 pass 5 was visible on #270 at preparation ([batch](https://github.com/evanroden/msapo-generator/issues/270#issuecomment-7264224512)); all four issue-specific pass-5 reviews were read. Other steps are provisional carry-forward from the [20 November owner list](https://github.com/evanroden/msapo-generator/issues/270#issuecomment-7056964716), November plan, currently open owner labels and #1083 crosswalk; reconcile against newly posted pass-5 batches before signing off. No code acceptance implied. #941 remains with Azure cards. #877's later decision is retained below.

## Decisions (answer only if not already settled)

- **D1** — [#877](https://github.com/evanroden/msapo-generator/issues/877): External development patch: authorized reconstruction or record unavailable? **Already answered 29 Nov: unavailable; no recovery or attribution.** No new decision required.
- **D2** — [#470](https://github.com/evanroden/msapo-generator/issues/470), [#487](https://github.com/evanroden/msapo-generator/issues/487): Ownership/capacity: apply the approved 29 Nov matrix or defer a newly identified exception? Existing decision stands; no blanket new approval. Record only a specific exception, if any.
- **D3** — [#439](https://github.com/evanroden/msapo-generator/issues/439): Viewer: current project only or historical access? **Already answered: current project only.** Do not reopen the historical-access requirement.
- **D4** — [#291](https://github.com/evanroden/msapo-generator/issues/291): Directory originals: indefinite or 30 days after most recent import? **Already answered: 30 days**, preserving history/access. Check disclosure below.
- **D5** — [#458](https://github.com/evanroden/msapo-generator/issues/458), [#276](https://github.com/evanroden/msapo-generator/issues/276): Accounts Receivable content. **Already answered 9 and 11 December:** the section takes reviewed, client-facing PDFs and may show ENFRA's own billing amounts, also in its typed notes and rows. The price check stays the same everywhere else.
- **D6** — [#456](https://github.com/evanroden/msapo-generator/issues/456): Water highlights. **Already answered 11 December:** the tool drafts the Water update and a person reviews it.
- **D7** — [#450](https://github.com/evanroden/msapo-generator/issues/450), [#498](https://github.com/evanroden/msapo-generator/issues/498): Design and assembly. **Already answered 11 December:** both MBCx improvements were approved. AI may propose readings, a person approves them, and a saved report is never read again on its own.

## Newest checks: added 27 December

The code for these is finished. What is left needs a real file, desktop Word or a phone. They are short and need none of the prepared files below. Start with N01.

### N01 — [#304](https://github.com/evanroden/msapo-generator/issues/304) · Desktop Word
1. On the live site, create a report with several sections from an uploaded design, and leave one section out. Open the downloaded Word file in desktop Word.
2. **Expected:** It opens without the "unreadable content" message. Every included section is there, and no page is empty where the other one was. The Finish page names the design that was used. If the message appears, keep the file and note which sections the report had.

### N02 — [#1641](https://github.com/evanroden/msapo-generator/issues/1641) · Desktop Word
1. Create a report whose Capital table runs onto a second page, and open it in desktop Word.
2. **Expected:** The table's last page has at least two rows, under repeated column headings.

### N03 — [#1639](https://github.com/evanroden/msapo-generator/issues/1639) · Real prior report
1. Start next month from a real report that has a proposal schedule. The Proposals section says None.
2. Press **Carry over proposals from the previous report**.
3. **Expected:** Each proposal shows the decision printed in the old report, or asks when that is unclear. No amounts appear.

### N04 — [#1709](https://github.com/evanroden/msapo-generator/issues/1709) · Real Capital schedule
1. Import a real Capital schedule, add a real replacement record for one asset, and apply the year it offers.
2. **Expected:** Only that asset at that site changes, in the preview, Word and PDF.

### N05 — [#1638](https://github.com/evanroden/msapo-generator/issues/1638) · Real Water packet
1. Upload a packet with a signed results page and a page that has only signatures. Put the pages in the order you want.
2. **Expected:** The results page is offered, with or without a photo on it. The signature-only page is left out. The preview, Word and PDF keep your order.

### N06 — [#1640](https://github.com/evanroden/msapo-generator/issues/1640) · Real training and inspection records
1. Upload a completed training record and an inspection record with readings. Review both and choose where each goes.
2. **Expected:** Each prints once, in the section you chose: Training Summary, Activity or Equipment Performance Issues.

### N07 — [#1634](https://github.com/evanroden/msapo-generator/issues/1634) · Real two-site work-order export
1. Upload the export and review its rows. Put one incident under Equipment Performance Issues.
2. **Expected:** The counts match the export and no site is asked for again. The incident prints once, only in that section.

### N08 — [#1635](https://github.com/evanroden/msapo-generator/issues/1635) · Real vendor report
1. Upload a vendor report that has payment instructions on one page.
2. **Expected:** That page is held because of its payment details, and no bank details appear in the report.

### N09 — [#1699](https://github.com/evanroden/msapo-generator/issues/1699) · iPhone
1. In Inspection measurements, open the "Reading to review" list and scroll the page by touch.
2. **Expected:** The chosen reading does not change.

### N10 — [#1637](https://github.com/evanroden/msapo-generator/issues/1637) · Real report from a contract with several sites
1. Upload last month's report for one site, check its pictures and save the report. Then start another site of the same contract and open its Word file.
2. **Expected:** The organization chart, both workflow diagrams and the contact page each print once, in that order. The second site starts with the chart and the diagrams already there, and with the contact page when it is a picture. None of them needs a second check.

### N11 — [#1642](https://github.com/evanroden/msapo-generator/issues/1642) · Clean-up of unfinished copies, from 28 January 2027
1. Under Administration → Storage maintenance, press "Check available storage".
2. **Expected:** It says how many unfinished report copies nobody has used for 30 days, how many stay, and why. It deletes nothing. Whether to switch the clean-up on is your decision; the steps are in [the clean-up notes](UNFINISHED_COPY_RETENTION_1642.md).

### N12 — [#305](https://github.com/evanroden/msapo-generator/issues/305) · Phone or tablet
1. In the Expense form, type a business purpose and stay in the field. Turn the device, then switch flight mode on and off again and wait until the page is back.
2. **Expected:** The words are still there, also after Next and Back. P19 to P22 below are the longer checks on real devices.

### N13 — [#1529](https://github.com/evanroden/msapo-generator/issues/1529) · Phone
1. Open a Monthly report. Go through a few sections with Next, Back and the section picker. Press **Shared report history** once while a preview above it is still loading.
2. **Expected:** Every press works the first time, and nothing moves away under your finger. You see one section at a time, with its preview below the fields. The picker keeps the name you chose, and nothing of the section before stays under the new heading.

### N14 — [#1780](https://github.com/evanroden/msapo-generator/issues/1780) · Real files of one month, two sites
1. Start a report from last month's combined report. Upload that month's files: the asset tracker, one file that covers both sites, and the water service report with its separate certificate.
2. **Expected:** The contract and both sites are filled in. The organization chart, both outage procedures and the contact page already have their places; each still needs your look. The file for both sites does not ask for a site. On the Sources page the tracker is one line with **Leave out**, not hundreds of questions. The certificate is the last page of the Water section.

## One-time fixture preparation (repository checkout, no production changes)

Use Python 3.12, requirements in `requirements-dev.lock`, LibreOffice for the renderer and a newly made disposable local QA folder. The source fixtures are owned by this repository; `tests/fixtures/monthly_report/imperfect_vendor_chemical/MANIFEST.json` records their expected names, SHA-256 and intended review/exclusion.

```bash
python -m pip install -r requirements-dev.lock
mkdir -p /tmp/msapo-owner-202612/pack /tmp/msapo-owner-202612/directory
unzip -q runtime/qa_fixtures/ENFRA_Synthetic_Imperfect_Vendor_Chemical_QA_Pack.zip -d /tmp/msapo-owner-202612/pack
python -m scripts.qa_monthly_report_outputs
cp test-artifacts/monthly-synthetic/SYNTHETIC-Word-report.docx /tmp/msapo-owner-202612/starting.docx
python - <<'PY'
from pathlib import Path
from scripts.qa_reviewed_work_orders import CSV
from scripts.directory_retention_fixture import write_fixture
root = Path('/tmp/msapo-owner-202612')
(root / 'synthetic-reviewed-wo.csv').write_bytes(CSV)
write_fixture(root / 'directory')
PY
```

To make the one reusable **mixed-size page-and-picture set** used throughout this session, create only invented marks. All files stay outside the repository; derived copies must not be substituted for originals when checking immutable SHA-256.

```bash
python - <<'PY'
from pathlib import Path
import pymupdf
from PIL import Image, ImageDraw
root = Path('/tmp/msapo-owner-202612')
doc = pymupdf.open()
for i,(w,h) in enumerate(((612,792),(792,612),(612,792)), 1):
    p = doc.new_page(width=w, height=h)
    p.insert_text((45,70), f'SYNTHETIC TEST ONLY — page {i}', fontsize=16)
    for x,y,mark in ((20,20,'TL'),(w-100,20,'TR'),(20,h-40,'BL'),(w-100,h-40,'BR')):
        p.insert_text((x,y+12), f'{mark}-{i}', fontsize=10)
doc.save(root / 'synthetic-mixed-3-pages.pdf')
for name,color in (('north',(35,85,155)),('south',(170,85,45))):
    im = Image.new('RGB',(640,320),'white')
    ImageDraw.Draw(im).rectangle((24,24,616,296),outline=color,width=16)
    ImageDraw.Draw(im).text((45,145),'SYNTHETIC '+name.upper(),fill=color)
    im.save(root / f'synthetic-{name}-chart.png')
PY
```

Files are also discoverable at [`runtime/qa_fixtures/`](../runtime/qa_fixtures/) (fixture pack), [`tests/fixtures/monthly_report/imperfect_vendor_chemical/`](../tests/fixtures/monthly_report/imperfect_vendor_chemical/) (manifest/regenerator), [`scripts/qa_monthly_report_outputs.py`](../scripts/qa_monthly_report_outputs.py) (synthetic Word/PDF), [`scripts/qa_reviewed_work_orders.py`](../scripts/qa_reviewed_work_orders.py) (CSV bytes), [`scripts/directory_retention_fixture.py`](../scripts/directory_retention_fixture.py) (workbook) and [`scripts/qa_expense_adaptive.py`](../scripts/qa_expense_adaptive.py) (invented Expense journey). Modify only *disposable copies* to construct negative cases. Where a step needs synthetic manifest corruption, 205 rows, API failure or near-limit resource conditions, use an isolated local server and data directory; **do not attempt that variant on the deployed shared app**. No manual test is marked passed by this document.


**Session boundary:** fixture generation and synthetic rehearsal are isolated local only. Do not add test/example sites or data to a served tool. Owner-only authentic comparisons are private, on separately authorized existing context; record SHA and pass/fail only, no private source hashes/files/contacts/screenshots. No production writes, paid AI/reader, email, Smartsheet, hosting/auth/quota changes. Served acceptance is a future owner action only after exact About SHA and relevant green CI; if not authorized or safely isolated, mark blocked. Native Word means desktop Microsoft Word opening the actual download, not LibreOffice preview. Physical device and screen reader must actually be used.

## First: 22 priority outcomes (ordered)

### P01 — F03 · Authentic files + served app
[#281](https://github.com/evanroden/msapo-generator/issues/281), [#297](https://github.com/evanroden/msapo-generator/issues/297). Fixture: AUTH01 and confirmed AUTH03; synthetic prior/current starting.docx rehearsal.

1. Start a fresh current-month draft with prior-month source; verify cover month, date mapping and explicit exclusions; add one current fact, save/reopen and export.
2. Record exact build, observed result and any missing prerequisite. **Expected:** Old claims, completions and omitted pages never become current; current evidence alone is dated and retained.

### P02 — F04 · Authentic files + native Word
[#286](https://github.com/evanroden/msapo-generator/issues/286), [#487](https://github.com/evanroden/msapo-generator/issues/487), [#304](https://github.com/evanroden/msapo-generator/issues/304), [#486](https://github.com/evanroden/msapo-generator/issues/486), [#287](https://github.com/evanroden/msapo-generator/issues/287). Fixture: starting.docx plus formatted invented thermal XLSX; private two-table reference.

1. Import both capacity tables, check all 120 cells against source including blanks, zeros, units, dates and percentages; toggle Include/Omit, edit report-only, reopen and export.
2. Record exact build, observed result and any missing prerequisite. **Expected:** Both complete schemas, alignment, headers and exact displayed values survive; no cross-site or MBCx mutation.

### P03 — F05 · Authentic files + native Word
[#455](https://github.com/evanroden/msapo-generator/issues/455), [#789](https://github.com/evanroden/msapo-generator/issues/789), [#304](https://github.com/evanroden/msapo-generator/issues/304), [#488](https://github.com/evanroden/msapo-generator/issues/488). Fixture: starting.docx with synthetic grouped roster; private current roster.

1. Confirm status/effective dates and categories from the current reference; import, review unnamed rows, edit one named contact, reopen and export.
2. Record exact build, observed result and any missing prerequisite. **Expected:** No invented contact, duplicate band or monetary field; current statuses and complete roster survive.

### P04 — F06 · Authentic files + native Word
[#304](https://github.com/evanroden/msapo-generator/issues/304), [#470](https://github.com/evanroden/msapo-generator/issues/470), [#492](https://github.com/evanroden/msapo-generator/issues/492). Fixture: starting.docx plus invented Capital/End-of-life schedule; private approved schedules.

1. Import historical and current-period schedules; approve only eligible contract/site rows, omit a report-only row, save/reopen and export.
2. Record exact build, observed result and any missing prerequisite. **Expected:** Historical and current content retains labels, exact order and cells; no silent default promotion or money.

### P05 — F07 · Authentic files + native Word
[#474](https://github.com/evanroden/msapo-generator/issues/474), [#475](https://github.com/evanroden/msapo-generator/issues/475), [#1168](https://github.com/evanroden/msapo-generator/issues/1168), [#304](https://github.com/evanroden/msapo-generator/issues/304). Fixture: synthetic north/south chart PNGs and two private contract diagrams.

1. Import each contract's diagram without manual classification first; review uncertain mappings, save, reopen and export both; check other contract and prior version.
2. Record exact build, observed result and any missing prerequisite. **Expected:** Correct automatic classification or truthful unresolved state; no cross-contract bleed, picture loss or passive write.

### P06 — F11 · Authentic files + native Word
[#283](https://github.com/evanroden/msapo-generator/issues/283), [#304](https://github.com/evanroden/msapo-generator/issues/304), [#1168](https://github.com/evanroden/msapo-generator/issues/1168). Fixture: starting.docx and private complete contact matrix.

1. Map picture-only/contact conversion where supported; verify names against current reference; compare full matrix to source in downloaded Word/PDF after save/reopen.
2. Record exact build, observed result and any missing prerequisite. **Expected:** Full fit, centering, mapped current contacts, no clipped rows or obsolete headers; unsupported mapping explicitly held.

### P07 — F08 · Served app
[#491](https://github.com/evanroden/msapo-generator/issues/491), [#497](https://github.com/evanroden/msapo-generator/issues/497), [#299](https://github.com/evanroden/msapo-generator/issues/299). Fixture: starting.docx plus mixed PDF and full pack.

1. From fresh report record first action/first useful current and next preview latency; go directly to Review; navigate long/empty sections and cold Water.
2. Record exact build, observed result and any missing prerequisite. **Expected:** Relevant current/next pages prepare early, correct order/position; record measured cold/warm times and compare same workload only.

### P08 — F09 · Served app
[#293](https://github.com/evanroden/msapo-generator/issues/293), [#497](https://github.com/evanroden/msapo-generator/issues/497). Fixture: same full synthetic report, two browsers.

1. Rapidly edit, remove source, navigate, reopen, switch tabs and generate while old preview is pending; compare last revision and actual downloads.
2. Record exact build, observed result and any missing prerequisite. **Expected:** No stale page overtakes edit; no false no-op acknowledgment, removed pages stay removed, viewer/export exact current identity.

### P09 — F10 · Physical device + served app
[#491](https://github.com/evanroden/msapo-generator/issues/491), [#305](https://github.com/evanroden/msapo-generator/issues/305). Fixture: same full workload.

1. During upload/render type unblurred text, tap navigation and edit rows on physical device; record input/settled latency and resource observations.
2. Record exact build, observed result and any missing prerequisite. **Expected:** Responsive controls and committed text survive; no tier increase or paid work; record actual timings.

### P10 — F12 · Served app
[#298](https://github.com/evanroden/msapo-generator/issues/298), [#302](https://github.com/evanroden/msapo-generator/issues/302), [#303](https://github.com/evanroden/msapo-generator/issues/303). Fixture: starting.docx with ambiguous source and two tabs.

1. Count first useful actions on fresh/resume/blocked/error states; inspect diagnostic/recovery clutter, sticky navigation and first action timing; recover conflicting edits.
2. Record exact build, observed result and any missing prerequisite. **Expected:** No overlapping controls or misleading readiness; saved work/history intact and correction path clear.

### P11 — F14 · Authentic files + physical device
[#451](https://github.com/evanroden/msapo-generator/issues/451), [#300](https://github.com/evanroden/msapo-generator/issues/300), [#450](https://github.com/evanroden/msapo-generator/issues/450). Fixture: mixed PDF and private MBCx document.

1. Upload complete authentic document once; repeat in another browser and physical device, inspect first/middle/last and all page corners after reopen/export.
2. Record exact build, observed result and any missing prerequisite. **Expected:** All intended pages once, optional controls not required; honest over-limit refusal and no existing content lost.

### P12 — F15 · Authentic files + served app
[#1169](https://github.com/evanroden/msapo-generator/issues/1169), [#284](https://github.com/evanroden/msapo-generator/issues/284), [#300](https://github.com/evanroden/msapo-generator/issues/300). Fixture: mixed vendor/chemical pack, same-name changed copy.

1. Upload early monthly batch once, review source reads and replace same filename with changed bytes; overlap two results and cancel one.
2. Record exact build, observed result and any missing prerequisite. **Expected:** Only current selected bytes/results apply; valid siblings, review decisions and unrelated edits survive. Require deployed #1227 or successor evidence before retest.

### P13 — F15a · Authentic files + served app
[#1169](https://github.com/evanroden/msapo-generator/issues/1169), [#277](https://github.com/evanroden/msapo-generator/issues/277). Fixture: vendor/chemical pack and private source records.

1. Review each dated service/chemical fact against source page and negation/quantity; correct an ambiguous fact, save/reopen/export.
2. Record exact build, observed result and any missing prerequisite. **Expected:** Only verified current-period claims with source links; no invented completion or misclassified performer.

### P14 — F15b · Authentic files + native Word
[#1170](https://github.com/evanroden/msapo-generator/issues/1170), [#495](https://github.com/evanroden/msapo-generator/issues/495), [#276](https://github.com/evanroden/msapo-generator/issues/276). Fixture: synthetic pending/declined proposal table and private reviewed source.

1. Confirm explicit declined status (not mere quote receipt), correct one status, reopen and inspect all Word parts and PDF pixels.
2. Record exact build, observed result and any missing prerequisite. **Expected:** Unconfirmed stays unconfirmed; approved declined descriptions appear once and no client-facing prices.

### P15 — F15c · Authentic files + native Word
[#1169](https://github.com/evanroden/msapo-generator/issues/1169), [#300](https://github.com/evanroden/msapo-generator/issues/300), [#282](https://github.com/evanroden/msapo-generator/issues/282). Fixture: mixed pack and mixed-size PDF; private service/chemical pages.

1. Replace one owned page deliberately, check captions/order and all authorized service/chemical attachments after reopening/export.
2. Record exact build, observed result and any missing prerequisite. **Expected:** Only intended occurrence replaced; no old or duplicate screenshot, historical attachment not current claim.

### P16 — R01 · Authentic files + native Word
[#1168](https://github.com/evanroden/msapo-generator/issues/1168), [#473](https://github.com/evanroden/msapo-generator/issues/473), [#1166](https://github.com/evanroden/msapo-generator/issues/1166). Fixture: starting.docx plus distinct synthetic chart/logo/photo marks and private combined-picture reference.

1. Exercise single-image and four-slot recovery, unsupported contact conversion, sparse headings and combined-picture import; replace one item and reopen.
2. Record exact build, observed result and any missing prerequisite. **Expected:** All distinct occurrences and source-bound choices retained, unsupported content visible/held, adjacent genuine content preserved.

### P17 — R02 · Served app
[#298](https://github.com/evanroden/msapo-generator/issues/298), [#302](https://github.com/evanroden/msapo-generator/issues/302). Fixture: starting.docx plus pending different-period source.

1. Open saved editors with pending source review, navigate, edit, reload and deliberately accept/reject pending source.
2. Record exact build, observed result and any missing prerequisite. **Expected:** Notice distinguishes saved current target from pending source throughout; saved editors and edits never disappear.

### P18 — R03 · Authentic files + native Word
[#304](https://github.com/evanroden/msapo-generator/issues/304), [#1166](https://github.com/evanroden/msapo-generator/issues/1166), [#1167](https://github.com/evanroden/msapo-generator/issues/1167), [#1161](https://github.com/evanroden/msapo-generator/issues/1161). Fixture: starting.docx; private AUTH01/02/03.

1. Run fresh import, edit/clear/re-enter, save, reopen and actual Word/PDF export for all three private references; inspect every section/page, cover long title/following text, contact layout and sparse headings.
2. Record exact build, observed result and any missing prerequisite. **Expected:** Expected retained/withheld facts, 12 sections, branding, grayscale, TOC, tables, no money, originals/history intact; no prior replay substitutes.

### P19 — D02 · Physical device
[#305](https://github.com/evanroden/msapo-generator/issues/305). Fixture: full synthetic Monthly plus PO/Expense harnesses.

1. On physical Safari open portrait; enter Expense, use editor and reference side by side; repeat Monthly/PO.
2. Record exact build, observed result and any missing prerequisite. **Expected:** Usable open portrait space, controls reachable, no overlay; actual Safari not simulated WebKit.

### P20 — D03 · Physical device
[#305](https://github.com/evanroden/msapo-generator/issues/305). Fixture: same synthetic drafts on actual foldable.

1. Use book and tabletop postures; inspect reported segment/crease and positions.
2. Record exact build, observed result and any missing prerequisite. **Expected:** Correct real fold signal and crease avoidance; no certification if hardware absent.

### P21 — D04 · Physical device
[#305](https://github.com/evanroden/msapo-generator/issues/305), [#302](https://github.com/evanroden/msapo-generator/issues/302). Fixture: same drafts with pending text.

1. Type using physical keyboard/IME, fold, rotate, dismiss keyboard, reconnect and return.
2. Record exact build, observed result and any missing prerequisite. **Expected:** Exact text, focus, selection and reading position retained; no duplicate save.

### P22 — D05 · Physical device
[#305](https://github.com/evanroden/msapo-generator/issues/305). Fixture: same drafts in narrow physical browser.

1. Tap narrow controls and inspect warning at top/middle/bottom scroll positions; zoom and compare overflow in all workflows.
2. Record exact build, observed result and any missing prerequisite. **Expected:** Touch targets work first tap, warning fully visible, no unintended horizontal clipping; partial if warning overlaps.


## Native Word — remaining checks (reuse priority observations)

Use starting.docx / chart PNGs / mixed PDF / work-order CSV as named; disposable variants only. Shortest first within each group. Each entry is one observation; reuse earlier evidence only when it covers every listed criterion. Earlier reviews are provisional until pass-5 reconciliation.

### W01 — [#717](https://github.com/evanroden/msapo-generator/issues/717) ([review](https://github.com/evanroden/msapo-generator/issues/717#issuecomment-7048131947))
1. Two site/date CSV variants WO-A/wo-a; same-day conflict vs distinct date/site counts, save/reopen and Section 2 output.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### W02 — [#479](https://github.com/evanroden/msapo-generator/issues/479) ([review](https://github.com/evanroden/msapo-generator/issues/479#issuecomment-7016799191))
1. Upload two-page PDF locally, inspect editable rows/receipts; edit/save/reopen and inspect first/last Word/PDF rows and unsupported-file warning.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### W03 — [#481](https://github.com/evanroden/msapo-generator/issues/481) ([review](https://github.com/evanroden/msapo-generator/issues/481#issuecomment-7048088480))
1. Two-site/two-month rows, unknown trade, manual aggregate; review totals, output Section 2 incomplete-source wording, mapped IDs and no price leakage.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### W04 — [#454](https://github.com/evanroden/msapo-generator/issues/454) ([review](https://github.com/evanroden/msapo-generator/issues/454#issuecomment-7016942933))
1. Two-site 12-month DOCX with blank and zero; edit October site B only, reopen, roll; compare original/current Word/PDF exact columns/sites and no future entries.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### W05 — [#731](https://github.com/evanroden/msapo-generator/issues/731) ([review](https://github.com/evanroden/msapo-generator/issues/731#issuecomment-7016840952))
1. In disposable storage reopen pinned report with copied malformed latest-master manifest, edit/save, Apply refuses, restore/retry; inspect pinned content and Word/PDF layout.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### W06 — [#474](https://github.com/evanroden/msapo-generator/issues/474) ([review](https://github.com/evanroden/msapo-generator/issues/474#issuecomment-7016972828))
1. Publish distinct A/B diagrams, replace A, reopen old A/B/empty C, roll and Use/omit; correct pictures/terminology, neighboring contacts unchanged, no passive writes; native Word/PDF.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### W07 — [#437](https://github.com/evanroden/msapo-generator/issues/437) ([review](https://github.com/evanroden/msapo-generator/issues/437#issuecomment-7016842437))
1. Desktop/narrow Upload new/Already uploaded, change destination, cancel invalid source, retry; passive focus no reread; save/reopen, Word/PDF correct destination and old pages unchanged.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### W08 — [#455](https://github.com/evanroden/msapo-generator/issues/455) ([review](https://github.com/evanroden/msapo-generator/issues/455#issuecomment-7016944669))
1. Import DOCX with two bands, three named contacts and unnamed phone-only row; review ambiguity, move one contact, cancel blank Add, reopen; Word/PDF exactly three contacts/groups, no money.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### W09 — [#290](https://github.com/evanroden/msapo-generator/issues/290) ([review](https://github.com/evanroden/msapo-generator/issues/290#issuecomment-7048177323))
1. Two tabs, A/B contact scopes/report-only row: Apply, independent edit, Undo, reload/stale conflict; inspect changed rows, omissions, group/blank fields, editable contact table/PDF; retain artwork.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### W10 — [#495](https://github.com/evanroden/msapo-generator/issues/495) ([review](https://github.com/evanroden/msapo-generator/issues/495#issuecomment-7048127430))
1. One proposal table immediately populates Section 11; inspect physical rows, statuses/unknown cells; correct/save/reopen; Word/PDF Section 11 once, both statuses, source unchanged/no unauthorized money.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### W11 — [#286](https://github.com/evanroden/msapo-generator/issues/286) ([review](https://github.com/evanroden/msapo-generator/issues/286#issuecomment-7016823939))
1. Formatted XLSX and leading-blank TAB/pipe source; correct row, verify formatted values/alignment; two-site capacity Include off/on, save/reopen, keyboard route separate from MBCx; Word/PDF headings/values.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### W12 — [#1136](https://github.com/evanroden/msapo-generator/issues/1136) ([review](https://github.com/evanroden/msapo-generator/issues/1136#issuecomment-7264219030))
1. Synthetic cleared terminal picture roster: open exact-commit Word/PDF; header-only terminal page gone, roster cells, headers and unrelated pages unchanged. Code evidence gap remains for combined tail/table/header preservation.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### W13 — [#280](https://github.com/evanroden/msapo-generator/issues/280) ([review](https://github.com/evanroden/msapo-generator/issues/280#issuecomment-7016878636))
1. Two distinct equal-description proposals, save/carry, edit second, reopen; both once in output. With 205 rows edit Activity/first/last, reopen all 205; Create refuses at 200 but edits work; explicitly omit five and export 200 with edit.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### W14 — [#296](https://github.com/evanroden/msapo-generator/issues/296) ([review](https://github.com/evanroden/msapo-generator/issues/296#issuecomment-7016911363))
1. Over-limit caption/tall chart/wide row, targeted refusal/correct/export. Isolated master VML/control/customXml/bookmark/style/theme/image canaries: inspect DOCX parts/every PDF page/native Word. Disposable PDF failure: Word ready, separate retry exact revision.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### W15 — [#475](https://github.com/evanroden/msapo-generator/issues/475) ([review](https://github.com/evanroden/msapo-generator/issues/475#issuecomment-7048087088))
1. Two independent browsers/two contracts/sites: reopen standing items without upload, report-only correction/Leave out, stale overlap, two rollovers, old version; disposable compatible-version restart and hashes; native Word/PDF applicable items once, history intact.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### W16 — [#283](https://github.com/evanroden/msapo-generator/issues/283) ([review](https://github.com/evanroden/msapo-generator/issues/283#issuecomment-7016825215))
1. Choose between two plausible cover photos and repeat explicit No cover photograph; Continue/reopen/next month; compare portrait/landscape crop and adjacent art in actual Word/PDF; two transparent marks on light/dark backgrounds preserve alpha, white details and proportions.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### W17 — [#498](https://github.com/evanroden/msapo-generator/issues/498) ([review](https://github.com/evanroden/msapo-generator/issues/498#issuecomment-7016914196))
1. Generate twice from pinned accepted state, compare canonical DOCX section/row/image and PDF geometry across three layouts. Failed/unaccepted proposal cannot replace approved fact/source after reopen. Approve/reject existing/proposed/untested assembly contract, not new AI processing.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.


## Physical phone or tablet — remaining checks (reuse priority observations)

Use same synthetic draft, chart PNGs and invented receipts; real device. Shortest first within each group. Each entry is one observation; reuse earlier evidence only when it covers every listed criterion. Earlier reviews are provisional until pass-5 reconciliation.

### T01 — [#435](https://github.com/evanroden/msapo-generator/issues/435) ([review](https://github.com/evanroden/msapo-generator/issues/435#issuecomment-7016840519))
1. Phone/tablet empty photo intake, collapse Photo 2, edit Photo 3, Review/back/reload; touch/keyboard, retained caption/collapse, density 1–6/page in Word/PDF.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### T02 — [#434](https://github.com/evanroden/msapo-generator/issues/434) ([review](https://github.com/evanroden/msapo-generator/issues/434#issuecomment-7016918533))
1. After carry, first paint shows current Training before annual matrix; edit/cancel two events, clear note, adjust standing, reopen and inspect Section 12 Word/PDF.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### T03 — [#282](https://github.com/evanroden/msapo-generator/issues/282) ([review](https://github.com/evanroden/msapo-generator/issues/282#issuecomment-7016805281))
1. Physical photo edit: blank/conflicting captions, same-byte source/photo both orders, remove/re-add/reorder, correct Photo 3, density 1–6; reopen, Word/PDF and original unchanged.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### T04 — [#436](https://github.com/evanroden/msapo-generator/issues/436) ([review](https://github.com/evanroden/msapo-generator/issues/436#issuecomment-7048201553))
1. Desktop and phone/tablet Tab to direct contact Edit, type/Cancel/Done, focus/summary; two tabs edit/delete/recreate, stale action retains pending/neighbor; reopen and grouped Word/PDF.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### T05 — [#294](https://github.com/evanroden/msapo-generator/issues/294) ([review](https://github.com/evanroden/msapo-generator/issues/294#issuecomment-7016917167))
1. Physical phone/tablet failed receipt Remove/Retry without preview; Vendor/Job retains scope but source/site/date change revokes; two split lines save/reopen, one original, native XLSX/PDF totals; no submission/email.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### T06 — [#496](https://github.com/evanroden/msapo-generator/issues/496) ([review](https://github.com/evanroden/msapo-generator/issues/496#issuecomment-7048129072))
1. Annual versus dated event source, incomplete row unknown; same/different-row two-browser edits, reimport/reopen without duplicates; physical touch current-month first; native Word/PDF chronology, labels, blank table count.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### T07 — [#486](https://github.com/evanroden/msapo-generator/issues/486) ([review](https://github.com/evanroden/msapo-generator/issues/486#issuecomment-7048124609))
1. Phone/tablet find both capacity routes without MBCx/Scorecards; two sites known/unknown units, report-only edit, touch/keyboard save/reopen; native notes/custom formatting/date/percent geometry; other site/standing unchanged.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### T08 — [#279](https://github.com/evanroden/msapo-generator/issues/279) ([review](https://github.com/evanroden/msapo-generator/issues/279#issuecomment-7048155120))
1. Two synthetic tabs delete/recreate edited Training row: stale refusal, pending text/Add-as-new; disjoint annual/current edits, Cancel/retry/custom column/unknown hours; touch keyboard; Word/PDF event once, no internal token, pagination.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.


## Screen reader — remaining checks (reuse priority observations)

Use starting.docx / directory workbook; actual screen reader when required. Shortest first within each group. Each entry is one observation; reuse earlier evidence only when it covers every listed criterion. Earlier reviews are provisional until pass-5 reconciliation.

### A01 — [#725](https://github.com/evanroden/msapo-generator/issues/725) ([review](https://github.com/evanroden/msapo-generator/issues/725#issuecomment-7016839132))
1. Isolated Chromium desktop/390px literal non-clickable markup/link/email labels; Tab through native date/number fields and verify values.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### A02 — [#289](https://github.com/evanroden/msapo-generator/issues/289) ([review](https://github.com/evanroden/msapo-generator/issues/289#issuecomment-7016826010))
1. Damaged manifest + healthy sibling: landing/admin warning, literal labels, Tab/Enter desktop/narrow, repair/decline then refresh; unchanged healthy data/revisions.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### A03 — [#288](https://github.com/evanroden/msapo-generator/issues/288) ([review](https://github.com/evanroden/msapo-generator/issues/288#issuecomment-7048176100))
1. Region/aliased/incomplete workbook; header override, explicit contract/site confirmation, single/batch mapping and stale save; Tab literal labels desktop/narrow; reload A/B with no cross-contract contact.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### A04 — [#301](https://github.com/evanroden/msapo-generator/issues/301) ([review](https://github.com/evanroden/msapo-generator/issues/301#issuecomment-7048178667))
1. Physical touch/screen reader: RFI Add focus once, Cancel/blank not exported, contact/capital edit return focus. Desktop/390px onsite/proposal/RFI/contact/capital/replacement Add/Edit/Close/switch/Remove/Undo, unblurred edit/stale tab; reopen and Word/PDF tables.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.


## Authentic files — remaining checks (reuse priority observations)

Use starting.docx rehearsal; separately authorized private reference only for parity. Shortest first within each group. Each entry is one observation; reuse earlier evidence only when it covers every listed criterion. Earlier reviews are provisional until pass-5 reconciliation.

### F01 — [#281](https://github.com/evanroden/msapo-generator/issues/281) ([review](https://github.com/evanroden/msapo-generator/issues/281#issuecomment-7048156283))
1. Synthetic abbreviated prior cover vs future body date: explicit month, reopen, dated output. Privately verify AUTH01 and owner-confirmed AUTH03; compare two months’ native Word/PDF dates/omissions, old version.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### F02 — [#450](https://github.com/evanroden/msapo-generator/issues/450) ([review](https://github.com/evanroden/msapo-generator/issues/450#issuecomment-7048219134))
1. Reconcile parent against child results/approved design, record S3.2 one-click complete PDF action/output/source/version; privately compare installed master identity with approved reference (Section 10, contents/dividers/geometry), accept differences and ensure public evidence sanitized.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### F03 — [#271](https://github.com/evanroden/msapo-generator/issues/271) ([review](https://github.com/evanroden/msapo-generator/issues/271#issuecomment-7048153786))
1. Grouped-cover/control, source labels/one replacement, above-budget optional fallback, correction save/reopen/excluded pages, native editable text/geometry. Privately replay unchanged AUTH01/02/03 and approved source cover; edit/reopen, independently expected Word/PDF content, label fallback honestly.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### F04 — [#304](https://github.com/evanroden/msapo-generator/issues/304) ([review](https://github.com/evanroden/msapo-generator/issues/304#issuecomment-7048200098))
1. Privately select existing AUTH01 prior month/same site, AUTH02 same contract/other site, AUTH03 genuine half-finished current month; pre-record retained/withheld facts and served About SHA. Edit/clear/re-enter/save/reopen all three; inspect all twelve sections, cover/branding, grayscale, editable tables, TOC, every DOCX/PDF page, money/private canaries and unchanged hashes/history; accept/reject design.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### F05 — [#1145](https://github.com/evanroden/msapo-generator/issues/1145), [#1147](https://github.com/evanroden/msapo-generator/issues/1147), [#1149](https://github.com/evanroden/msapo-generator/issues/1149) ([review](https://github.com/evanroden/msapo-generator/issues/270#issuecomment-7264224512))
1. Privately replay each approved historical source at reviewed SHA c95beaa8, save/reopen/export. Compare against private no-cleanup baseline: retained cells, physical sections, headers and package parts exact; #1145/#1149 only obsolete break removed, adjacent divider correct and other page pixels unchanged except automatic page numbers; #1147 only label text/rectangle changes and equal page count. Inspect affected PDF pages. #1145 still has negative-control and interior bookmark code gaps. Record SHA/pass/fail only.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.


## Served app / isolated rehearsal — remaining checks (reuse priority observations)

Use starting.docx, synthetic pack, work-order CSV or directory workbook as named; isolated namespace. Shortest first within each group. Each entry is one observation; reuse earlier evidence only when it covers every listed criterion. Earlier reviews are provisional until pass-5 reconciliation.

### S01 — [#22](https://github.com/evanroden/msapo-generator/issues/22) ([review](https://github.com/evanroden/msapo-generator/issues/22#issuecomment-7016792085))
1. PO unreadable quote, visible error, Retry/Paste text, no traceback/stale result; replace valid text clears failure; oversize refusal placement.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### S02 — [#284](https://github.com/evanroden/msapo-generator/issues/284)
1. Upload malformed file plus valid synthetic siblings, retry with same name/new bytes; valid files, edits and source identity retained, no stale result.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### S03 — [#428](https://github.com/evanroden/msapo-generator/issues/428) ([review](https://github.com/evanroden/msapo-generator/issues/428#issuecomment-7016837039))
1. Record served About SHA/health, preview disposable PDF; inspect only new log lines for fitz warning; exact-SHA Adaptive gate if needed; no hosting change.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### S04 — [#219](https://github.com/evanroden/msapo-generator/issues/219)
1. In isolated shared fixture workflow select synthetic original, Start, save/reopen, download original; confirm exact bytes, report history and no source mutation.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### S05 — [#295](https://github.com/evanroden/msapo-generator/issues/295) ([review](https://github.com/evanroden/msapo-generator/issues/295#issuecomment-7016916225))
1. Expense two receipts, split second, request previews, remove first while loading, refresh/re-add same bytes; only new first preview, second split retained, correct XLSX/PDF.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### S06 — [#21](https://github.com/evanroden/msapo-generator/issues/21)
1. In isolated PO workflow create synthetic history and reopen after restart; inspect history and persistent backup/recovery without production disk changes; prior work retained.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### S07 — [#438](https://github.com/evanroden/msapo-generator/issues/438) ([review](https://github.com/evanroden/msapo-generator/issues/438#issuecomment-7016917872))
1. Empty/populated/repeat-month and independent PDF/save failure states; count actual Review/Create/outcome actions/labels, next-action copy, no historical percentage without identical baseline.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### S08 — [#497](https://github.com/evanroden/msapo-generator/issues/497) ([review](https://github.com/evanroden/msapo-generator/issues/497#issuecomment-7048130558))
1. Fresh all-section direct Review without visits; early/late values/order/empties; edit during delayed render/last fingerprint, reopen/fail/retry; exact downloaded PDF A vs viewer, edit B retires A.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### S09 — [#458](https://github.com/evanroden/msapo-generator/issues/458)
1. In the synthetic 12-section report, type an invoice amount in the Accounts Receivable notes and rows. Then try the same amount in Activity, and a bank account number and a vendor-invoice total in Accounts Receivable. **Expected:** the preview, Word and PDF show the invoice amount in Accounts Receivable; the other three are refused.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### S10 — [#291](https://github.com/evanroden/msapo-generator/issues/291)
1. Import/confirm the invented retention workbook, save/reload and inspect import and Storage captions. Both say 30 days since latest import; contacts/history unchanged. Do not age or purge genuine originals.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### S11 — [#777](https://github.com/evanroden/msapo-generator/issues/777)
1. Save and replay a synthetic picture in disposable browser recovery, then reload and reopen; valid picture and other edits survive. Malformed/oversize replay remains isolated, no shared-store fault injection.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### S12 — [#465](https://github.com/evanroden/msapo-generator/issues/465) ([review](https://github.com/evanroden/msapo-generator/issues/465#issuecomment-7016974457))
1. Disposable admin install A/B, inspect/download read-only identities/hashes, passive manifest unchanged; damage copied latest metadata, old A-pinned report exports, new Apply refuses, missing A blocks; no production master change.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### S13 — [#292](https://github.com/evanroden/msapo-generator/issues/292) ([review](https://github.com/evanroden/msapo-generator/issues/292#issuecomment-7016880892))
1. Stage active A, select B without Start, reload, Start B/Reset; active/selected labels and original downloads. Near displayed 24-hour/128-MiB disposable reservation budget, verify active protection/refusal/recovery; no real purge.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### S14 — [#472](https://github.com/evanroden/msapo-generator/issues/472) ([review](https://github.com/evanroden/msapo-generator/issues/472#issuecomment-6994690119))
1. PR [#988](https://github.com/evanroden/msapo-generator/pull/988) open; effective route limits. Then owner: Below/at/above primary/alternate DOCX/evidence/shelf/capacity, MB/MiB and binding refusal, storage ≠ parser acceptance; desktop/390px guidance.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### S15 — [#439](https://github.com/evanroden/msapo-generator/issues/439)
1. Generate current synthetic PDF A then B; reset/reopen, compare exact downloaded page pixels, position/loading/error states; no old report access, no regeneration/history mutation, PDF-only label. Repeat keyboard/physical screen reader and narrow device.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### S16 — [#276](https://github.com/evanroden/msapo-generator/issues/276) ([review](https://github.com/evanroden/msapo-generator/issues/276#issuecomment-7016800510))
1. PR [#1000](https://github.com/evanroden/msapo-generator/pull/1000) merged; requalify safe technical projection. Then owner: Marked image/technical table, edit/reload, all Word/PDF pixels/package, technical facts retained; authorized authentic parity if needed.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### S17 — [#278](https://github.com/evanroden/msapo-generator/issues/278) ([review](https://github.com/evanroden/msapo-generator/issues/278#issuecomment-7016803142))
1. PR [#1042](https://github.com/evanroden/msapo-generator/pull/1042) merged; requalify field/row conflict and mutation integrity. Then owner: Unblurred Upload/Add/Remove/Done, exact notes/clear/reload, one-page OCR reread, two tabs conflicting edits, both recoverable versions and Word/PDF.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### S18 — [#287](https://github.com/evanroden/msapo-generator/issues/287) ([review](https://github.com/evanroden/msapo-generator/issues/287#issuecomment-6994744173))
1. PR [#1025](https://github.com/evanroden/msapo-generator/pull/1025) merged; requalify explicit reuse preserving override/Omit. Then owner: Two sites/months, 0/NR/blank, rename/reused title, ambiguous reader, two-tab stale save/visible retry, passive browse no write; compare revisions and Word/PDF.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### S19 — [#21](https://github.com/evanroden/msapo-generator/issues/21) ([review](https://github.com/evanroden/msapo-generator/issues/21#issuecomment-7048117935))
1. Gap: authenticated server-side contract authorization for learned-data administration; recovery boundary unverified. Then owner: Approve administrator/contract access, audit fields, contact/PO retention and backup ownership; read-only encrypted backup/disposable restore receipt, no hosted disk action.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### S20 — [#471](https://github.com/evanroden/msapo-generator/issues/471) ([review](https://github.com/evanroden/msapo-generator/issues/471#issuecomment-6994672998))
1. PR [#988](https://github.com/evanroden/msapo-generator/pull/988) open; bounded staging and admission. Then owner: Ordinary primary/alternate Starting picker not shelf, supported >24 MiB and below/at/above variants, first refusal, SHA, retry/no truncation or duplicate, full Word/PDF, Chromium/WebKit/390px.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### S21 — [#297](https://github.com/evanroden/msapo-generator/issues/297) ([review](https://github.com/evanroden/msapo-generator/issues/297#issuecomment-7016808175))
1. PR [#1034](https://github.com/evanroden/msapo-generator/pull/1034) merged; requalify row-level exclusions across rollover. Then owner: Omit/reinclude text/table/photo, first/last source-page reentry, occurrence restore/reimport; wrong scope/priced/legal/signature held; save/reopen/roll and Word/PDF/history.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### S22 — [#460](https://github.com/evanroden/msapo-generator/issues/460) ([review](https://github.com/evanroden/msapo-generator/issues/460#issuecomment-7048082652))
1. Gap: imported static/native-field/absent TOC classification/reconciliation; generated shell PAGEREF alone insufficient. Then owner: Synthetic three TOC variants, misleading heading, omitted section and three-page attachment; Word field refresh/click TOC links, compare PDF physical destinations and original hash.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### S23 — [#462](https://github.com/evanroden/msapo-generator/issues/462) ([review](https://github.com/evanroden/msapo-generator/issues/462#issuecomment-6994656176))
1. PR [#971](https://github.com/evanroden/msapo-generator/pull/971) merged; requalify media decode/rendition and atomic resource bounds. Then owner: Local below/at/above compressed/expanded/XML/media/native-art limits, first rejecting stage, same-name retry, original hash/edits, Word/PDF media geometry, peak RSS/CPU/temp.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### S24 — [#302](https://github.com/evanroden/msapo-generator/issues/302) ([review](https://github.com/evanroden/msapo-generator/issues/302#issuecomment-7016913067))
1. Two synthetic tabs divergent edits, scope/author/time/design, later save then stale choice preserves both; missing source leaves unrelated content editable. Two reports/paginated histories, viewing no version, Start over preserves history. Disposable PDF/save failure independent retries, real outputs/unchanged version count.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### S25 — [#473](https://github.com/evanroden/msapo-generator/issues/473) ([review](https://github.com/evanroden/msapo-generator/issues/473#issuecomment-6994691338))
1. PR [#988](https://github.com/evanroden/msapo-generator/pull/988) open, [#1007](https://github.com/evanroden/msapo-generator/pull/1007) merged; staging/retry. Then owner: Fail/replace in ordinary picker, sibling/edits/version intact; delayed old response cannot overtake replacement; correct source/card summary, reopen and master unchanged.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### S26 — [#293](https://github.com/evanroden/msapo-generator/issues/293) ([review](https://github.com/evanroden/msapo-generator/issues/293#issuecomment-7016882004))
1. PR [#972](https://github.com/evanroden/msapo-generator/pull/972) merged; requalify A→B→A request-generation/source-revision gating. Then owner: Selected/disabled radio, empty/rejected input, page 2 no rescue click; Prepared-by Tab/Shift+Tab/Ctrl/Cmd+Enter, delayed/cancelled/failed renders, hidden tab, same-name replacement; focus/current labels.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### S27 — [#480](https://github.com/evanroden/msapo-generator/issues/480) ([review](https://github.com/evanroden/msapo-generator/issues/480#issuecomment-6994659371))
1. PRs [#991](https://github.com/evanroden/msapo-generator/pull/991)/[#975](https://github.com/evanroden/msapo-generator/pull/975) merged; requalify DOCX physical grid and date choice. Then owner: Normal/merged/site/date headers and multiline first/last cells, ambiguous raw row, edit/reopen/reimport/remap, original SHA and Section 2 Word/PDF no prices.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### S28 — [#284](https://github.com/evanroden/msapo-generator/issues/284) ([review](https://github.com/evanroden/msapo-generator/issues/284#issuecomment-6994701567))
1. PR [#1007](https://github.com/evanroden/msapo-generator/pull/1007) merged; requalify rejected-original retry and blob accounting. Then owner: Local good/bad/good MPO/PDF/DOCX/XLSX/ZIP and limits, exact error, healthy siblings, retry/reload/output; decide pre-existing rejected blobs inventory/retention vs separately approved removal; no live deletion.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### S29 — [#439](https://github.com/evanroden/msapo-generator/issues/439) ([review](https://github.com/evanroden/msapo-generator/issues/439#issuecomment-7048202836))
1. Gap: authenticated per-page retained/historical artifact access missing; current-session only. Decide accept narrower scope or commission trusted delivery. Then owner: Synthetic PDF A→B, invalid/expired ticket/reset/reopen, raster vs exact download, position/keyboard/narrow/screen-reader announcements, PDF-only label, history unchanged/no regeneration.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### S30 — [#458](https://github.com/evanroden/msapo-generator/issues/458) ([review](https://github.com/evanroden/msapo-generator/issues/458#issuecomment-7048056709))
1. Covered by S09 since the December decisions (see D5); nothing separate to do.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### S31 — [#791](https://github.com/evanroden/msapo-generator/issues/791) ([review](https://github.com/evanroden/msapo-generator/issues/791#issuecomment-6994679671))
1. PR [#1004](https://github.com/evanroden/msapo-generator/pull/1004) merged; requalify impossible dates/status/page attribution. Then owner: Impossible ISO/slash vs valid ISO/leap/ambiguous dates, separate not-completed status; page warning, original unchanged, explicit interpretation/no guessed period; reopen and Section 2 Word/PDF no unsupported action/money.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### S32 — [#478](https://github.com/evanroden/msapo-generator/issues/478) ([review](https://github.com/evanroden/msapo-generator/issues/478#issuecomment-6994658894))
1. PR [#956](https://github.com/evanroden/msapo-generator/pull/956) open, [#1001](https://github.com/evanroden/msapo-generator/pull/1001) merged; duplicate status and headerless rows. Then owner: BOM comma vs quoted semicolon/multiline/zero-padded IDs; explicit date locale and conflict review, correct/save/reopen same/changed SHA, multi-site/month CSV/XLSX totals/exclusions.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### S33 — [#219](https://github.com/evanroden/msapo-generator/issues/219) ([review](https://github.com/evanroden/msapo-generator/issues/219#issuecomment-7048119488))
1. Gap: 32 MiB shared-original cap and no safe larger-file admission or authorized agent-usable private Library-to-fixture transfer with independent expected facts. Then owner: Private hash-only catalog and receipts from two distinct verified served commits; confirm AUTH03, replay AUTH01/02/03 import/correct/clear/re-enter/reopen in native Word/PDF; immutable original/history.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### S34 — [#299](https://github.com/evanroden/msapo-generator/issues/299) ([review](https://github.com/evanroden/msapo-generator/issues/299#issuecomment-6994635642))
1. PRs [#962](https://github.com/evanroden/msapo-generator/pull/962)/[#1013](https://github.com/evanroden/msapo-generator/pull/1013) merged; requalify ordered Back/Next and first-visibility preview. Then owner: Empty/long sections, initial relevant page, scroll/caret/Review/back/reload, physical zoom, cold Water and screen-reader labels, no toolbar/jump selector, compare exports.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### S35 — [#300](https://github.com/evanroden/msapo-generator/issues/300) ([review](https://github.com/evanroden/msapo-generator/issues/300#issuecomment-7016810976))
1. PR [#959](https://github.com/evanroden/msapo-generator/pull/959) open; [#1015](https://github.com/evanroden/msapo-generator/pull/1015) merged. Safe source routing and whole-file contribution. Then owner: One native source task across DOCX/PDF/XLSX/email/photo, deliberate reading distinct from insertion/no passive paid work, cancel/retry/include/exclude/order, six photos 1–6/page, reopen and Word/PDF totals.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### S36 — [#285](https://github.com/evanroden/msapo-generator/issues/285) ([review](https://github.com/evanroden/msapo-generator/issues/285#issuecomment-7016879817))
1. PRs [#999](https://github.com/evanroden/msapo-generator/pull/999)/[#1000](https://github.com/evanroden/msapo-generator/pull/1000) merged; requalify immutable source/page quotes and outbound safe projection. Then owner: Wrong quantity/day/year then matching fact, linked edits/save/reopen/Word/PDF, copied prompts omit contacts/roster. Inspect actual payload only if already independently authorized; no new paid calls.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### S37 — [#303](https://github.com/evanroden/msapo-generator/issues/303) ([review](https://github.com/evanroden/msapo-generator/issues/303#issuecomment-6994652872))
1. PRs [#962](https://github.com/evanroden/msapo-generator/pull/962)/[#964](https://github.com/evanroden/msapo-generator/pull/964) merged; requalify source-first continuous newcomer editor. Then owner: Fresh/resume/import/unresolved/output/error desktop/390px; same-state action/text/control counts, targeted correction, no false approval, date/issue controls; all sections and progress/photos/issues/evidence/status/contacts survive reopen/output.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### S38 — [#298](https://github.com/evanroden/msapo-generator/issues/298) ([review](https://github.com/evanroden/msapo-generator/issues/298#issuecomment-6994634491))
1. PRs [#1009](https://github.com/evanroden/msapo-generator/pull/1009)/[#964](https://github.com/evanroden/msapo-generator/pull/964)/[#983](https://github.com/evanroden/msapo-generator/pull/983) merged; requalify loaded-source identity and object evidence. Then owner: Ambiguous/unknown/same/other site, named pointer/keyboard repair, ready/blocked/Continue, source/target/privacy copy desktop/390px, mixed table/image/unknown counts; correct/reimport/reopen and accepted/omitted exports.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### S39 — [#476](https://github.com/evanroden/msapo-generator/issues/476) ([review](https://github.com/evanroden/msapo-generator/issues/476#issuecomment-6994658322))
1. PR [#956](https://github.com/evanroden/msapo-generator/pull/956) open; [#1001](https://github.com/evanroden/msapo-generator/pull/1001)/[#1041](https://github.com/evanroden/msapo-generator/pull/1041) merged. Duplicate headers, physical first row and count exclusivity. Then owner: Native CSV/PDF/DOCX raw/mapped fields and receipts, ambiguous date/status/site/type and blank/zero, changed-source reimport and correction, held/duplicate/omitted reconciliation, no paid reading, native Word/PDF.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### S40 — [#305](https://github.com/evanroden/msapo-generator/issues/305) ([review](https://github.com/evanroden/msapo-generator/issues/305#issuecomment-6994731190))
1. PRs [#1039](https://github.com/evanroden/msapo-generator/pull/1039)/[#985](https://github.com/evanroden/msapo-generator/pull/985)/[#1042](https://github.com/evanroden/msapo-generator/pull/1042)/[#981](https://github.com/evanroden/msapo-generator/pull/981) merged; adaptive/resource matrix not requalified. Then owner: Physical iOS/iPad Safari and Android Chrome Monthly/PO/Expense edit/rotate/keyboard/preview; screen reader 200/400% zoom, labels/announcements/focus; reconnect/two tabs/downloads; served SHA/receipts; no business submissions/paid reads.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

### S41 — [#277](https://github.com/evanroden/msapo-generator/issues/277) ([review](https://github.com/evanroden/msapo-generator/issues/277#issuecomment-6994657023))
1. PRs [#1004](https://github.com/evanroden/msapo-generator/pull/1004)/[#1014](https://github.com/evanroden/msapo-generator/pull/1014)/[#1019](https://github.com/evanroden/msapo-generator/pull/1019) merged; requalify local dates/negative events/site, coverage and pre-reader routing. Then owner: Two-page wrapped negative/positive vendor plus mixed CSV/TXT/DOCX site-bearing files and healthy sibling; no unapproved reads, suppress incidental contacts not technical IDs; Section 2 once, Section 6 unchanged; page/image select/edit/replace/reopen, receipts/output; private parity if required.
2. Record observed result, exact build and output if applicable. **Expected:** the stated preservation/refusal/geometry or accessibility conditions all hold; otherwise FAIL or BLOCKED.

## Issue → step index

Priority packets are indexed even when their narrower child issue is already settled; this does not reopen a child. For open issues with more than one step, complete every applicable subcheck. [#941](https://github.com/evanroden/msapo-generator/issues/941) is excluded. Pass-5 coverage is provisional beyond CO15; no owner check is marked passed.

| Issue | Step(s) |
| --- | --- |
| [#21](https://github.com/evanroden/msapo-generator/issues/21) | S06, S19 |
| [#22](https://github.com/evanroden/msapo-generator/issues/22) | S01 |
| [#219](https://github.com/evanroden/msapo-generator/issues/219) | S04, S33 |
| [#271](https://github.com/evanroden/msapo-generator/issues/271) | F03 |
| [#276](https://github.com/evanroden/msapo-generator/issues/276) | D5, P14, S16 |
| [#277](https://github.com/evanroden/msapo-generator/issues/277) | P13, S41 |
| [#278](https://github.com/evanroden/msapo-generator/issues/278) | S17 |
| [#279](https://github.com/evanroden/msapo-generator/issues/279) | T08 |
| [#280](https://github.com/evanroden/msapo-generator/issues/280) | W13 |
| [#281](https://github.com/evanroden/msapo-generator/issues/281) | P01, F01 |
| [#282](https://github.com/evanroden/msapo-generator/issues/282) | P15, T03 |
| [#283](https://github.com/evanroden/msapo-generator/issues/283) | P06, W16 |
| [#284](https://github.com/evanroden/msapo-generator/issues/284) | P12, S02, S28 |
| [#285](https://github.com/evanroden/msapo-generator/issues/285) | S36 |
| [#286](https://github.com/evanroden/msapo-generator/issues/286) | P02, W11 |
| [#287](https://github.com/evanroden/msapo-generator/issues/287) | P02, S18 |
| [#288](https://github.com/evanroden/msapo-generator/issues/288) | A03 |
| [#289](https://github.com/evanroden/msapo-generator/issues/289) | A02 |
| [#290](https://github.com/evanroden/msapo-generator/issues/290) | W09 |
| [#291](https://github.com/evanroden/msapo-generator/issues/291) | D4, S10 |
| [#292](https://github.com/evanroden/msapo-generator/issues/292) | S13 |
| [#293](https://github.com/evanroden/msapo-generator/issues/293) | P08, S26 |
| [#294](https://github.com/evanroden/msapo-generator/issues/294) | T05 |
| [#295](https://github.com/evanroden/msapo-generator/issues/295) | S05 |
| [#296](https://github.com/evanroden/msapo-generator/issues/296) | W14 |
| [#297](https://github.com/evanroden/msapo-generator/issues/297) | P01, S21 |
| [#298](https://github.com/evanroden/msapo-generator/issues/298) | P10, P17, S38 |
| [#299](https://github.com/evanroden/msapo-generator/issues/299) | P07, S34 |
| [#300](https://github.com/evanroden/msapo-generator/issues/300) | P11, P12, P15, S35 |
| [#301](https://github.com/evanroden/msapo-generator/issues/301) | A04 |
| [#302](https://github.com/evanroden/msapo-generator/issues/302) | P10, P17, P21, S24 |
| [#303](https://github.com/evanroden/msapo-generator/issues/303) | P10, S37 |
| [#304](https://github.com/evanroden/msapo-generator/issues/304) | N01, P02, P03, P04, P05, P06, P18, F04 |
| [#305](https://github.com/evanroden/msapo-generator/issues/305) | N12, P09, P19, P20, P21, P22, S40 |
| [#428](https://github.com/evanroden/msapo-generator/issues/428) | S03 |
| [#434](https://github.com/evanroden/msapo-generator/issues/434) | T02 |
| [#435](https://github.com/evanroden/msapo-generator/issues/435) | T01 |
| [#436](https://github.com/evanroden/msapo-generator/issues/436) | T04 |
| [#437](https://github.com/evanroden/msapo-generator/issues/437) | W07 |
| [#438](https://github.com/evanroden/msapo-generator/issues/438) | S07 |
| [#439](https://github.com/evanroden/msapo-generator/issues/439) | D3, S15, S29 |
| [#450](https://github.com/evanroden/msapo-generator/issues/450) | D7, P11, F02 |
| [#451](https://github.com/evanroden/msapo-generator/issues/451) | P11 |
| [#454](https://github.com/evanroden/msapo-generator/issues/454) | W04 |
| [#455](https://github.com/evanroden/msapo-generator/issues/455) | P03, W08 |
| [#456](https://github.com/evanroden/msapo-generator/issues/456) | D6 |
| [#458](https://github.com/evanroden/msapo-generator/issues/458) | D5, S09, S30 |
| [#460](https://github.com/evanroden/msapo-generator/issues/460) | S22 |
| [#462](https://github.com/evanroden/msapo-generator/issues/462) | S23 |
| [#465](https://github.com/evanroden/msapo-generator/issues/465) | S12 |
| [#470](https://github.com/evanroden/msapo-generator/issues/470) | D2, P04 |
| [#471](https://github.com/evanroden/msapo-generator/issues/471) | S20 |
| [#472](https://github.com/evanroden/msapo-generator/issues/472) | S14 |
| [#473](https://github.com/evanroden/msapo-generator/issues/473) | P16, S25 |
| [#474](https://github.com/evanroden/msapo-generator/issues/474) | P05, W06 |
| [#475](https://github.com/evanroden/msapo-generator/issues/475) | P05, W15 |
| [#476](https://github.com/evanroden/msapo-generator/issues/476) | S39 |
| [#478](https://github.com/evanroden/msapo-generator/issues/478) | S32 |
| [#479](https://github.com/evanroden/msapo-generator/issues/479) | W02 |
| [#480](https://github.com/evanroden/msapo-generator/issues/480) | S27 |
| [#481](https://github.com/evanroden/msapo-generator/issues/481) | W03 |
| [#486](https://github.com/evanroden/msapo-generator/issues/486) | P02, T07 |
| [#487](https://github.com/evanroden/msapo-generator/issues/487) | D2, P02 |
| [#488](https://github.com/evanroden/msapo-generator/issues/488) | P03 |
| [#491](https://github.com/evanroden/msapo-generator/issues/491) | P07, P09 |
| [#492](https://github.com/evanroden/msapo-generator/issues/492) | P04 |
| [#495](https://github.com/evanroden/msapo-generator/issues/495) | P14, W10 |
| [#496](https://github.com/evanroden/msapo-generator/issues/496) | T06 |
| [#497](https://github.com/evanroden/msapo-generator/issues/497) | P07, P08, S08 |
| [#498](https://github.com/evanroden/msapo-generator/issues/498) | D7, W17 |
| [#717](https://github.com/evanroden/msapo-generator/issues/717) | W01 |
| [#725](https://github.com/evanroden/msapo-generator/issues/725) | A01 |
| [#731](https://github.com/evanroden/msapo-generator/issues/731) | W05 |
| [#777](https://github.com/evanroden/msapo-generator/issues/777) | S11 |
| [#789](https://github.com/evanroden/msapo-generator/issues/789) | P03 |
| [#791](https://github.com/evanroden/msapo-generator/issues/791) | S31 |
| [#877](https://github.com/evanroden/msapo-generator/issues/877) | D1 |
| [#1136](https://github.com/evanroden/msapo-generator/issues/1136) | W12 |
| [#1145](https://github.com/evanroden/msapo-generator/issues/1145) | F05 |
| [#1147](https://github.com/evanroden/msapo-generator/issues/1147) | F05 |
| [#1149](https://github.com/evanroden/msapo-generator/issues/1149) | F05 |
| [#1161](https://github.com/evanroden/msapo-generator/issues/1161) | P18 |
| [#1166](https://github.com/evanroden/msapo-generator/issues/1166) | P16, P18 |
| [#1167](https://github.com/evanroden/msapo-generator/issues/1167) | P18 |
| [#1168](https://github.com/evanroden/msapo-generator/issues/1168) | P05, P06, P16 |
| [#1169](https://github.com/evanroden/msapo-generator/issues/1169) | P12, P13, P15 |
| [#1170](https://github.com/evanroden/msapo-generator/issues/1170) | P14 |
| [#1529](https://github.com/evanroden/msapo-generator/issues/1529) | N13 |
| [#1634](https://github.com/evanroden/msapo-generator/issues/1634) | N07 |
| [#1635](https://github.com/evanroden/msapo-generator/issues/1635) | N08 |
| [#1637](https://github.com/evanroden/msapo-generator/issues/1637) | N10 |
| [#1638](https://github.com/evanroden/msapo-generator/issues/1638) | N05 |
| [#1639](https://github.com/evanroden/msapo-generator/issues/1639) | N03 |
| [#1640](https://github.com/evanroden/msapo-generator/issues/1640) | N06 |
| [#1641](https://github.com/evanroden/msapo-generator/issues/1641) | N02 |
| [#1642](https://github.com/evanroden/msapo-generator/issues/1642) | N11 |
| [#1699](https://github.com/evanroden/msapo-generator/issues/1699) | N09 |
| [#1709](https://github.com/evanroden/msapo-generator/issues/1709) | N04 |

Record only sanitized pass/fail/blocked, exact SHA, browser/device and actual output observation. Keep authentic material private. Do not close or relabel issues from this document.
