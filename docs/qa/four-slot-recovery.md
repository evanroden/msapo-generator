# Four-slot recovery acceptance, local checkpoint

Refs #1168, #1083 R01. Base78aecd1130d49a5576ae1488195b079fff2b6137. No application changes.

```sh
PYTHONPATH=. python scripts/qa_four_slot_recovery_fixture.py /tmp/four-slot-sources
PYTHONPATH=.:tests python -m pytest -q tests/test_monthly_report_four_slot_recovery.py tests/test_monthly_report_start_conflicts.py tests/test_monthly_report_guided_image_conflicts.py tests/test_monthly_report_single_page_occurrence.py
```

Use a new output directory. Both sources and every person/action are invented. Four distinct, labeled-in-pixels images are built for organization chart, daytime procedure, after-hours procedure and contact page. Assign the four roles explicitly in the ordinary starting-report UI. The source's lack of paragraph captions is deliberate: finite picture-only recovery must not discard mixed text/image content. Source B contains no Activity so an unrelated manual Activity update can be checked exactly.

## Local checkpoint

The ordinary section-setup AppTest imports source A, saves a manual Activity edit, then imports B. Every Keep leaves Continue disabled. Each of four explicit Use decisions is required before continuing; neither staging nor importing overwrites the prior shared snapshot. All four imported pictures have one asset each, differ from their predecessors and still require fresh picture review. Manual Activity remains exact. New-session source replay is idempotent after explicit re-routing, while both original source files remain byte-identical.

Re-routing is an acceptance limit, not automatic role persistence: the saved original has four otherwise ambiguous pictures. On reopen Continue is initially disabled until the operator assigns their roles again. This test does not assert that routing choices persist automatically.

The local focused command passes74 cases, including2 new checks and72 existing conflict/guided/occurrence guards. Existing tests cover single-slot equal-byte independent sources, exact source replay, source/report/profile/CAS staleness, mixed-content ineligibility and scoped recovery. These are not substitutes for combined output evidence.

## Initial prototype failures, retained

- The first invented source used paragraph labels. The importer retained those paragraphs in the chart block, making it mixed text/image. Picture-only recovery correctly refused that slot. A separate picture-only fixture, with labels in pixels, isolates the authorized finite recovery shape. No eligibility guard changed.
- The first incoming fixture included its own Activity. Ordinary merge appended that independent source contribution to manual Activity, so an exact-manual-only assertion failed. The replacement fixture has only incoming pictures and no Activity contribution. No merge rule changed.
- A first new-session check omitted explicit role routing. Continue was disabled because the original pictures remained ambiguous. The final check explicitly verifies that initial disabled state and performs routing before replay; it does not weaken the gate or claim automatic role persistence.

## Still outstanding

No full R01 or R03 completion from this checkpoint. Needs independent review, checked-in changed-head CI, actual browser/pixels, fresh shared save and new-session390px reopen, fresh picture review, ordinary downloaded Word/PDF with every page inspected, exact decoded media and occurrence relationships, replaced-media absence, and combined source/CAS/cancellation/failure controls. Same-report contact rows are distinct from a new picture-owned contact page. A contact block with legitimate rows is mixed content and is not eligible for automatic picture replacement; preserve those rows via the explicit report-edit path, never by relaxing directory defaults or recovery eligibility. A separate bounded issue is required if a product defect is reproduced.

Original27 stays5/27. No paid testing, real reports, Azure changes, MBCx removal, preview expansion, cover fitting or renderer edits.
