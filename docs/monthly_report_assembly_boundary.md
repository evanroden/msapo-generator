# Monthly report assembly boundary and reproducibility acceptance

**Issue:** #498 (MR-030). **Status:** Engineering contract and synthetic regression coverage; final served/client acceptance remains under #304. Recovered from inactive #540 against main `1c8001ca6f4034bb03d847dd8709acd833cf33da`.

## Owner decision (2026-12-11)

Evan decided the architecture question this issue left open: **an optional AI reader may propose interpretations; a person approves; the saved result is canonical and final.** Rendering an unchanged saved draft must never silently re-interpret it. This supersedes the earlier "no AI-only or hybrid architecture approved" stance: the hybrid is approved in exactly this shape — proposals are reviewable and replaceable, acceptance is a human act, and assembly is deterministic over saved state. No new hosted model, OCR provider, or automatic background interpretation is approved by this decision; the reader entry points below are the existing ones.

### Where the optional reader may propose, and where acceptance happens

Proposal entry points (all produce reviewable candidates, never accepted state):

- `monthly_report_ai.extraction_request` / `normalize_facts` — model-extracted `EvidenceFact`s bound to source page quotations (`monthly_report_fact_provenance.anchored_fact_problem` rejects unanchored or changed evidence).
- `monthly_report_ai.drafting_request` / `normalize_draft` — drafted paragraphs (`DraftParagraph`) citing fact IDs; `monthly_report_ai_ui` presents them for review.
- `monthly_report_sources.suggest_facts`, `monthly_report_pdf_reader`, `ocr.extract_text` — deterministic/OCR source reading that feeds the same review surfaces.

Acceptance gates (the only paths from proposal to canonical state):

- `monthly_report_ai.reviewed_block` — refuses review when a cited fact is missing, evidence changed since drafting (`ai_evidence_fingerprint` mismatch), dates are unsupported, or numbers are unsupported; on success stamps `reviewed_fingerprint`.
- `monthly_report_ai.apply_suggestion` — merges an accepted suggestion without overwriting manual text and never blesses earlier unreviewed AI text.
- `monthly_report_checks.preflight` — a blocking `review` check ("Review the AI draft: …") makes `assemble_docx` refuse any draft whose AI-written block is unreviewed (`ResolvedBlock.reviewed` is `not ai_written or reviewed_fingerprint == fingerprint`).

Canonical state: accepted content lives in `ReportDraft`/`ResolvedBlock` with `references` (source page references via `monthly_report_sources.source_reference`), `ai_paragraphs` fact citations, and `ai_evidence_fingerprint`; `monthly_report_library.save_snapshot`/`load_snapshot` round-trip them unchanged.

Rendering: `monthly_report_docx.assemble_docx`/`generate_report` and `monthly_report_preview.render_preview` read only the saved draft. They do not import `monthly_report_ai*` (pinned by an import-graph test) and need no model response at export. Two deterministic normalizations run at the render boundary — `monthly_report_text_cleanup.clean_draft` and `monthly_report_asset_site_scope.scope_asset_tables_to_report` — operating on an in-memory copy; neither writes back to saved state nor consults a reader. `canonical_docx` normalizes ZIP timestamps/core properties so repeated assembly of an unchanged draft is byte-identical.

### What is existing behavior, what the decision changed, what is untested

- **Existing behavior (verified):** every gate and invariant above already held on main `9f279d7` before this record was updated; `tests/test_monthly_report_reproducibility_boundary.py` pins them (byte-identical re-assembly, render never calls the reader, unreviewed AI blocks assembly, provenance survives save/reopen, unsupported interpretations cannot be blessed, manual text survives suggestion application, three layout variants share the section-order contract) alongside the manifest contract in `tests/test_monthly_report_reproducibility_contract.py`.
- **Changed by the decision:** only the architecture stance — the hybrid propose/approve/canonical shape is now the approved design, so future reader work must enter through the proposal entry points and acceptance gates above rather than around them.
- **Untested coverage:** served/client acceptance remains under #304; the synthetic variants do not validate the roughly 36 discussed project variants, native-Word visual fidelity, or cross-software pagination.

## Existing implementation (verified against source paths)

1. **Source intake and interpretation:** `monthly_report_sources.ingest` and the specialized DOCX/PDF/CSV readers inspect originals into bounded source records and table/page evidence. Optional interpretation or AI can suggest text, facts or destination choices. A suggestion is not an approved report statement.
2. **Review and source provenance:** `ReportDraft` stores selected `ResolvedBlock` values, editable rows/tables, asset hashes/captions, references and included `ReportFollowUp` records. Source evidence has immutable identifiers/fingerprints and physical page/item references. A manual correction changes the accepted draft; it is not reconstructed from a fresh model response on export.
3. **Saved state:** Browser recovery and shared report snapshot are separate durability paths. Saving and reopening must retain the canonical draft, its source/asset provenance and deliberate omissions. Do not treat a file's classification, mere upload or stale AI proposal as permission to change confirmed rows.
4. **Deterministic assembly:** `assemble_docx` performs preflight and acknowledgment checks before building Word content from the selected draft and pinned native design (or the generic fallback). `generate_report` then prepares the Word package and derives the PDF using the configured converter. This path does **not** require a new source-reader or model answer for each generation. PDF conversion and package timestamps can differ at the byte level without changing the intended content.

## Added bounded validation

`app/monthly_report_reproducibility.py` is an **audit helper** used by tests and explicit diagnostics. It has no normal product-flow caller. Normal generation remains one-pass; existing source-integrity checks, preflight and approvals remain enabled.

- `canonical_input_manifest` records the report identity/period, **actual SHA-256 of the pinned Word template/shell**, active sections in output order with their visible numbers, block schema and accepted values, used source fingerprints, included issue/proposal cards, divider/cover assets and their content-addressed hashes when an asset loader is provided.
- `canonical_docx_manifest` reads an officially generated Word package and records ordered paragraph text and style names, explicit page/section breaks, native table cell text/merges, body/header/footer picture hashes, paragraph drawing extents and packaged media hashes. It deliberately ignores ZIP timestamps, core-property metadata and arbitrary relationship IDs. Existing byte-determinism tests remain in place.
- `verify_repeated_assembly` performs **two** Word generations for testing through the existing assembler and preflight, supplying the current draft fingerprint. It compares the selected input snapshot before/after and the structural Word outputs. A mismatch fails the diagnostic without replacing a saved version or retrying interpretation. Calling it is not a human approval or permission to export unreviewed content.
- Three independently constructed generic-shell variants cover a single facility, multiple sites with optional omissions, and a regional report with an accepted table and divider image. Controls check changed accepted rows, ZIP timestamp changes, unselected source proposals and selected source fingerprints.
- A separate synthetic native-master case saves and reopens a draft through the existing library APIs, advances the isolated default master, and verifies that the reopened report retains its original design bytes, accepted content and snapshot history. It uses a synthetic Word master and no customer records.
- Reader guards cover the actual `monthly_report_sources.ingest`/`suggest_facts`, `ocr.extract_text`/`_ocr_request` and `monthly_report_ai.request_json` entry points. Deterministic inspection of the pinned native design remains allowed.
- The optional two-pass Word/PDF case uses the repository's `requires_libreoffice` capability gate and compares PDF page text and dimensions. An environment without the Writer/Calc import filters skips that case; a skip is not output acceptance. Hosted converter requirements remain unchanged.

## Comparison and evidence limits

The input manifest is a selected-content/provenance diagnostic, not a complete encoding of every renderer input. It does not include persisted native-art/source-view approval receipts. The output manifest omits hyperlink destinations, bookmark and section-to-header/footer associations, detailed section/table geometry and styles, drawing dimensions within table cells, and some cell paragraph boundaries. Equal manifests alone cannot establish visual equivalence or identical approval state. Existing byte, geometry, source-scope, approval and native-layout tests remain authoritative for their respective controls.

The helper accepts **officially generated packages**, not arbitrary uploads. Its compressed-size and per-part checks are not a comprehensive untrusted-DOCX admission policy or aggregate expanded-media budget. Do not wire it into source intake or automatic production generation without a separate bounded resource design.

These synthetic checks cannot establish pixel-perfect brand geometry, correct visible two-digit divider clipping, fully supported OCR, cross-software pagination, or the final UMMC report's fidelity. Save/reopen is through library APIs, not a native browser. A generated DOCX package is not a rendered Word/PDF visual review, and the three generic variants plus one synthetic master do not cover every project variant.

## Proposed acceptance / future changes

- A report stored under a named contract/site/month and pinned design must always give the same visible section order, selected content, page references and graphic placement semantics on repeated generation from that unchanged state. If the input or template changes while rendering, report the stale state instead of publishing it as current.
- Reader proposals are reviewable, source-bound and replaceable (owner decision above). Unknown/missing/site-ambiguous fields are not filled automatically; a failed reader must not erase human-authored entries.
- Preserve financial/price exclusions, site scope, source identities and existing edit conflict checks. No new hosted model, OCR, paid provider or automatic background interpretation is approved in this issue.
- Actual served acceptance still requires a saved/reopened report, a known source/template revision, two real downloaded DOCX/PDF results, comparisons of the output semantic manifest plus representative rendered pages, and explicit review of any differences. Test all relevant native/source variants independently; do not extrapolate from the three synthetic examples to the roughly 36 discussed project variants.
- Any future automatic use of these manifests in production must have a bounded CPU/memory policy and must **never** log or publish client source text. This PR introduces no telemetry of report content.

## Coordination

#476 provides a separate normalized work-order review contract; #277 and #285 retain source-grounding controls; #304 owns full cross-section output acceptance. #460 handles truthful contents pagination, not this semantic comparison. This contract does not change their source or rendering code.
