# Four-slot combined acceptance and contact-geometry baseline

Refs #1168, #1174, #1083 R01. Base `9c74a5fdc07548b5eb6418ca828b1132914b3d8c`. Supporting tests and synthetic reproduction only. No application changes, no original27 completion credit.

## Reproduce local controls

```sh
PYTHONPATH=. python -m pytest -q tests/test_monthly_report_four_slot_refusals.py tests/test_monthly_report_four_slot_recovery.py tests/test_monthly_report_start_conflicts.py tests/test_monthly_report_guided_image_conflicts.py tests/test_monthly_report_single_page_occurrence.py tests/test_monthly_report_comparison_retry.py tests/test_monthly_report_sparse_inventory.py
```

The new module has 24 cases. It covers four staged choices under final profile CAS failure, snapshot race, changed staged source, publication failure, revision ABA, source ABA and upload removal; explicit retry, failed retry, one-shot admission, stale retry, one admitted Continue decode, equal-byte independent sources and changed binding context. Each Keep after all four Uses cancels the staged import. Original files and previous saved report remain intact. Upload removal means removing the unsaved source, not deleting the saved original.

The native contact case edits a real five-column source table through `edit_contacts`, explicitly removes the former contact picture through the report editor, then replaces the other three picture slots and imports the new contact artwork through ordinary merge. The edited prior table and unrelated Activity remain exact. The independent incoming source table also remains. It is not a duplicate to collapse merely because its contact looks similar.

The separate geometry-missing case deliberately adds rows to a picture-only source that has no Word tables. It records the existing #1174 output refusal before and after B import. This is not a passing output journey, and it is not a reason to relax native-layout or mixed-content guards.

## Ordinary hosted reproduction

All inputs are invented and both scripts use the fixed isolated synthetic QA route. They never open a client report or real directory. They need Playwright, Chrome at `/usr/bin/google-chrome-stable`, and the normal project dependencies; the verifier also needs PyMuPDF. Browser scripts are opt-in, not CI tests. Evidence output directories must be fresh. Local browser identity storage is evidence for this isolated session, not a file to commit or upload.

```sh
PYTHONPATH=. python scripts/qa_four_slot_recovery_fixture.py /tmp/picture-sources
PYTHONPATH=. python scripts/qa_four_slot_hosted.py /tmp/picture-sources /tmp/picture-first
PYTHONPATH=. python scripts/qa_four_slot_reopen.py /tmp/picture-first /tmp/picture-reopen
PYTHONPATH=. python scripts/qa_four_slot_verify.py /tmp/picture-sources /tmp/picture-first /tmp/picture-reopen

PYTHONPATH=. python scripts/qa_four_slot_native_contacts.py /tmp/contact-sources
PYTHONPATH=. python scripts/qa_four_slot_hosted.py /tmp/contact-sources /tmp/contact-first --native-contacts
PYTHONPATH=. python scripts/qa_four_slot_reopen.py /tmp/contact-first /tmp/contact-reopen
PYTHONPATH=. python scripts/qa_four_slot_verify.py /tmp/contact-sources /tmp/contact-first /tmp/contact-reopen --native-contacts
```

Do not substitute a real account/report URL. The scripts deliberately assign every picture role. The native-contact variant edits the prior phone field, removes its old contact picture explicitly and requires three finite recovery Uses, not four. Mixed rows never become picture-only replacement eligible. The picture-only variant requires four Uses. Both require fresh picture review, shared save, 390px reload and ordinary Word/PDF creation, followed by an independent browser context reading the same shared synthetic report.

The native-contact source generator adds a physical five-column table to both A and B. This is a different capability fixture, not a hidden workaround for #1174. The picture-only source still has zero native tables and its explicit editable-contact conversion still fails at generation.

## Observed on served main

On main `9c74a5fdc07548b5eb6418ca828b1132914b3d8c`, both checked-in browser workflows and fresh-context reopens completed. In each pair all 15 DOCX package parts and four PDF page pixels matched exactly. Four decoded B images and four drawing occurrences were present, with no A image pixels. Manual Activity appeared once. All pages of the first native-contact pair and first picture-only pair were visually inspected. The checked-in script rerun of the native-contact pair had exact pixels against the inspected native-contact pair. These are synthetic hosted results, not authentic R03 certification or physical-device Safari evidence.

The native-contact PDF has two current tables: the prior row's edited phone ending 0199, and the independent incoming row ending 0100. Both exact rows are expected. The generated source email wraps inside its cell without clipping. Sparse selected headings remain intentional; this packet authorizes no pruning.

## Mutation evidence

- Removing final replacement binding validation made all five changed-context tests fail.
- Removing Keep's retirement behavior made all four post-staging Keep cases fail because Continue incorrectly stayed enabled.
- Removing only `decisions.clear()` from review-scope rotation did not break the three ABA/removal cases: independent incarnation and binding checks still retired the old actions. This surviving redundant-guard mutant is recorded, not presented as a mutation kill.
- All runtime files were restored after each control experiment. No weakened gate is part of this change.

## Remaining

#1174 is open: explicit editable-contact conversion promises a table against a source with no native table geometry. Repair needs its own bounded implementation and independent review. Full #1168 acceptance remains open while that explicit path fails. R01/R03 remain open, original27 stays 5/27. No paid tests, real data, directory-default relaxation, hosting change, Azure work, MBCx removal, scheduler/cache expansion, cover fitting or unrelated renderer changes.
