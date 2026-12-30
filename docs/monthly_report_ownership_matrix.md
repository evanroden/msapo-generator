# Monthly Report ownership and carryover — current mechanisms and decision record

This is the bounded [#470 design deliverable](https://github.com/evanroden/msapo-generator/issues/470), refreshed against main `9cc96e6265fbf0ce40dbacf8d013cdc6b612e549` on 9 November 2026. It is **not a production data migration, runtime configuration, policy signoff or release approval**. The [matching JSON](monthly_report_ownership_matrix.json) is a review artifact, not input to the application. Updated 29 November 2026 to record the owner's decisions in issue #470 (comments 7246991453 and 7247095482, plus the [29 November 2026 decisions](https://github.com/evanroden/msapo-generator/issues/470#issuecomment-7264455377)): Q1–Q8 are all answered, the cover photo and Capital Renewal are Tier 2 (contract), the subcontractor roster and status are one merged Tier 3 row, and the worked examples use real contract and site names. The new rows' code anchors were verified against main `4b74c799ac97df4dceda3e68ff7f4654ebb9edd4`. Updated 29 December 2026: an approved organization chart, contact page picture or outage procedure now serves every site of its contract, and a new month takes the current version in place of an unchanged copy ([#1637](https://github.com/evanroden/msapo-generator/issues/1637)).

The earlier [#547](https://github.com/evanroden/msapo-generator/pull/547) / [#581](https://github.com/evanroden/msapo-generator/pull/581) artifacts describe an older main. This version preserves their 18 data/asset categories, adds two decided rows, merges the subcontractor roster/status rows into one, and uses real contract and site names in the six worked scenarios while separating current mechanisms from intended or unresolved policy. No application, stored schema, original, report, standing record, access rule or deployment changes in this work.

## How to read the evidence

The policy table records the narrow rule or proposed boundary for each item. Its **Evidence** cell qualifies that rule; it does not approve every related design choice. Each current-mechanism section states what the audited source actually does, gives exact code/test anchors and records limitations. The row's cited intake supports only the stated requirement; an implementation handoff is not owner policy approval.

- **explicit_requirement:** A cited owner intake explicitly requires the narrow boundary, such as contract-specific workflow diagrams.
- **meeting_intent:** Reuse was requested, but detailed authority, status or promotion semantics remain unsettled.
- **existing_implementation:** Verified current source behavior, not blanket business-policy or served acceptance.
- **proposed_policy:** A review proposal, not an installed action or permission to write.
- **open_decision:** A broader business choice remains unresolved; retain the separately described current behavior.

A saved report can contain draft or unreviewed material. Saving its snapshot preserves work; it does not prove that source, artwork or output approval has passed. The working report, a saved report revision, a profile/library version and a standing registry head are separate things.

Current company master geometry is also distinct from contract procedure artwork: [monthly_report_designs.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_designs.py) pins an installed design digest for a report. Its company-level layout mechanism does not make contract diagrams or client data universal.

## Standing owner rules

These rules were decided by the owner on 29 November 2026 and apply across the whole matrix. They are standing requirements, not verified current mechanisms.

Source: [owner decisions, 29 November 2026](https://github.com/evanroden/msapo-generator/issues/470#issuecomment-7264455377).

- **Upload identification:** everything in Tier 2 and Tier 3 should be identified by the tool automatically when a reference report is uploaded.
- **Authority:** anyone can do anything in the tool — never worry about people having "approval" for changes, since access to the tool is already regulated in Azure. This settles who installs a new design version, who publishes the roster, and who approves capital items: anyone.
- **Tester and example data:** tester and example data must not be included anywhere in the Render or Azure tool, especially in site selection boxes. This records the rule; removing any QA/test code or fixtures is separate work and is not done by this record.

## Policy and lifecycle matrix

The table is a decision-status summary. Read it with the current mechanisms below, especially the directory, capacity and Training shared-write exceptions. Thermal capacity is contract scope by the owner's 28 November 2026 decision in issue #470: values stay site-keyed, and every report shows all sites' numbers with the relevant row or rows highlighted.

| Data/asset | Scope | Evidence | Source of truth | Inheritance | Report override | Standing promotion | Conflict rule | New month |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| enfra_branding | organization | existing_implementation | Reviewed ENFRA entry in the shared logo catalog; report copies are pinned. | eligible_standing_defaults | A report's custom or omitted logo is not replaced by ordinary defaults; changing it does not edit the catalog. | approved_shared_save | standing_cas | retain_pinned |
| client_branding | contract | existing_implementation | Explicit client-contract mapping in the shared logo catalog, copied into the report. | eligible_standing_defaults | A populated or omitted report logo remains pinned; an explicit report replacement does not publish a new catalog mapping. | approved_shared_save | standing_cas | retain_pinned |
| section_design | organization | existing_implementation | The installed design version, pinned by digest for a report. | eligible_standing_defaults | Each report pins its installed design digest; no per-report design variant mechanism exists. Reports must not deviate from the installed design. | decision_required | standing_cas | retain_pinned |
| cover_photo | contract | explicit_requirement | Contract cover photograph, generally the same for all sites in the contract — usually the administration building for the entire contract; the report's selected cover_photo block retains its original/asset reference. | explicit_reuse | Use or omit a photograph for this report; leave catalog logos, installed design and historical versions unchanged. | not_applicable | report_cas | retain_pinned |
| workflow_business_hours | contract | explicit_requirement | Versioned procedure pictures of the canonical contract, shared by the report save that approves them or published explicitly. | eligible_standing_defaults | Keep populated or omitted report pages; explicit Use replaces procedure pictures while retaining adjacent notes and tables. A picture the report added or changed itself stays in this site's later months. | approved_shared_save | standing_cas | refresh_eligible_copy |
| workflow_after_hours | contract | explicit_requirement | Versioned procedure pictures of the canonical contract, shared by the report save that approves them or published explicitly. | eligible_standing_defaults | Keep populated or omitted report pages; explicit Use replaces procedure pictures while retaining adjacent notes and tables. A picture the report added or changed itself stays in this site's later months. | approved_shared_save | standing_cas | refresh_eligible_copy |
| section_selection | contract | existing_implementation | The contract's selected section set, expressed as a library-profile override of the default skeleton. | eligible_standing_defaults | A single report may omit or include a section for that report; report omissions are protected and do not feed back into the contract set. Anyone may change a report's section set; the tool remembers that report's set going forward. | decision_required | report_cas | retain_pinned |
| org_chart | contract | existing_implementation | Versioned contract chart, shared by the report save that approves it or published explicitly; an older single-site entry serves only until a contract chart exists. | eligible_standing_defaults | Explicit report use preserves adjacent notes/tables. A chart the report added or changed itself stays in this site's later months. | approved_shared_save | standing_cas | refresh_eligible_copy |
| facility_contacts | contract_site | existing_implementation | Contract directory with contract-wide contacts and explicit site records; separate report copies. A contact page that is a picture has its own contract-wide version. | eligible_standing_defaults | Manual/unproved tables and removals stay report-only; qualifying verified Library edits may also update only their bound directory sites. | qualified_automatic_keep | standing_cas | refresh_eligible_copy |
| thermal_capacity | contract | explicit_requirement | Current contract capacity history contains source-bound rows with explicit site_keys. | review_before_reuse | Existing manual/Omit report blocks stay pinned; an empty non-Omit block or unchanged pinned copy can refresh after a shared update. | approved_shared_save | standing_cas | retain_pinned |
| subcontractor_contacts | report | existing_implementation | One table of preferred subcontractors by work area type, with contact name, email and phone number, and a checkbox for whether ENFRA has an active MSA with them; reusable across that specific report. Roster and status are the same table. | review_before_reuse | Report-only edits, exclusions and imported pages never update the approved roster; an explicit, revision-checked publication or Use action is required. A report-only status correction does not republish the roster or create a new service event. | approved_shared_save | standing_cas | carry_context |
| capital_renewal | contract | existing_implementation | Report/profile Capital rows plus merged #684 versioned contract-approved master API and explicit site-selected occurrences. | review_before_reuse | Report-only correction/omission and replay guards remain authoritative; master revisions never overwrite report choices or historical snapshots. | approved_shared_save | standing_cas | carry_context |
| proposals | report | existing_implementation | Report proposal cards/tables with source occurrence, recorded decision and carried period. | carry_context_only | Saved explicit decisions and report omissions remain attributable to that report; they do not publish a shared contract status. | not_applicable | report_cas | carry_context |
| issues | report | existing_implementation | Canonical report issues/followups and their source/evidence references. | carry_context_only | Report visibility/Clear and resolution are distinct; a fresh Updated claim requires the existing current-period confirmation. | not_applicable | report_cas | carry_context |
| training_requirements | contract_site | existing_implementation | Versioned contract/year/site requirements registry, plus each report's pinned matrix reference. | eligible_standing_defaults | A pinned matrix survives rollover; requirements-grid edits/Add requirement/Start YEAR write shared requirements, unlike report-only notes and sessions. | explicit_matrix_edit | standing_cas | retain_pinned |
| training_events | report_month | existing_implementation | Report-bound training:events:v1 rows with dates, participants and hours. | never_automatic | Session edits/clear affect report content, not standing requirements or previously saved monthly sessions. | not_applicable | report_cas | reset |
| activity_work_orders | report_month | existing_implementation | Accepted report source rows/manual work with selected-site and period context. | never_automatic | Corrections and source selections belong to the working report and its saved versions; no automatic standing work-order publication. | not_applicable | report_cas | reset |
| monthly_attachments | report_month | existing_implementation | Selected section/source-page occurrences and reviewed report asset copies. | never_automatic | Page inclusion/caption/Omit changes report output; it does not delete an original or publish it as standing content. | not_applicable | report_cas | review_source |
| source_originals | source_archive | existing_implementation | Hash-verified stored originals and receipts; separate report references and shared reference shelves. | never_automatic | A new replacement has its own identity/review; a report reference or omission never edits bytes under an old source identity. | review_and_adopt | immutable_sha256 | review_source |

### Vocabulary

`eligible_standing_defaults` means an existing narrow first-use/default path, not permission to publish shared data. `explicit_reuse` requires the appropriate deliberate reviewed action. `carry_context_only` preserves historical context without creating new-month facts; `never_automatic` does not authorize automatic new-month inclusion.

`qualified_automatic_keep` describes the existing verified facility-contact edit path. `explicit_matrix_edit` describes shared Training requirements editing, including explicit year transition. `approved_shared_save`, `review_and_adopt` and `decision_required` are read with each row's evidence status; a proposed master has no current save action.

`standing_cas` and `report_cas` are separate expected-revision checks. `proposed_standing_cas` is a future design constraint, not an implemented store. `immutable_sha256` binds original bytes to their recorded digest.

`retain_pinned` does not adopt a newer standing value on rollover. `refresh_eligible_copy` permits the current verified working-copy refresh, not a historical snapshot rewrite. `reset` removes old monthly output, not its historical records or stored originals. `confirm_current` is a proposed status boundary where that row remains proposed.

## Current mechanisms and decision sources

### enfra_branding

**ENFRA brand logo / approved company identity.** The versioned branding catalog is shared. find_logo selects the explicit enfra entry for the company logo, while apply_defaults fills only an eligible empty brand_logo slot and preserves populated, omitted and caller-protected slots. Saving the catalog requires a named, confirmed actor and its current revision. Reports keep selected image bytes/references; catalog replacement does not rewrite their saved history.

**Boundary:** The existing organization-level ENFRA logo is distinct from contract workflow diagrams and contract-mapped client logos.

**Code:** [app/monthly_report_branding.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_branding.py) — `find_logo`, `apply_defaults`, `save_branding`, `restore_branding`.

**Existing synthetic test anchors:** [tests/test_monthly_report_branding.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/tests/test_monthly_report_branding.py) — `test_versioned_branding_pins_saved_report_and_restores_without_erasing_history`, `test_empty_brand_and_client_defaults_and_explicit_omit`.

**Decision evidence:** [owner_intake](https://github.com/evanroden/msapo-generator/issues/470) — Requests an ownership/carryover decision record; does not approve every proposed rule or authorize migration. [owner_intake](https://github.com/evanroden/msapo-generator/issues/470#issuecomment-7264455377) — Owner decision 29 November 2026 (Q2): Tier 1 "Branding" is ENFRA organisation branding only. Client branding is never, ever consistent across different contracts.

- The meeting intake does not define a new publishing-role model. This record neither expands catalog access nor generalizes its global scope to report content.

**Open choices:** None. Tier 1 Branding is ENFRA organisation branding only (owner decision 29 November 2026, Q2).

### client_branding

**Client logo and contract terminology.** find_logo selects a client logo only when the report contract is listed in that catalog entry. apply_defaults fills an eligible empty client_logo slot, verifies its bytes and reuses the saved artwork review; it does not approve an already pinned custom image. Catalog changes use a separate confirmed revisioned save, and old report snapshots retain their selected copies.

**Boundary:** Client branding is never, ever consistent across different contracts (owner decision 29 November 2026, Q2). Catalog storage is shared, but client-logo selection requires explicit membership for the target contract. One entry may list several contracts; an A-only mapping does not authorize B. Matching names or images do not create a mapping.

**Code:** [app/monthly_report_branding.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_branding.py) — `_logos`, `find_logo`, `apply_defaults`, `save_branding`.

**Existing synthetic test anchors:** [tests/test_monthly_report_branding_reuse.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/tests/test_monthly_report_branding_reuse.py) — `test_shared_defaults_do_not_review_pinned_custom_artwork_or_new_cover_photo`, `test_explicit_shared_logo_choice_reuses_review_but_later_custom_replacement_needs_review`.

**Decision evidence:** [owner_intake](https://github.com/evanroden/msapo-generator/issues/470) — Requests an ownership/carryover decision record; does not approve every proposed rule or authorize migration. [owner_intake](https://github.com/evanroden/msapo-generator/issues/470#issuecomment-7264455377) — Owner decision 29 November 2026 (Q2): Tier 1 "Branding" is ENFRA organisation branding only; client branding is never, ever consistent across different contracts.

- An existing code mapping is not evidence that a different client or contract has authorized that artwork.

### section_design

**Exact design of each section (installed design version).** The installed design version is pinned by digest for a report: state and render_profile_for resolve the installed design, _digest and _metadata verify the digest and identity against the recorded source and companion hashes, and a digest mismatch fails closed. Company-level layout is distinct from contract procedure artwork.

**Boundary:** The installed design applies to every report. New reports pin the current installed design; saved reports keep their pinned digest.

**Code:** [app/monthly_report_designs.py](https://github.com/evanroden/msapo-generator/blob/4b74c799ac97df4dceda3e68ff7f4654ebb9edd4/app/monthly_report_designs.py) — `state`, `render_profile_for`, `_digest`, `_metadata`.

**Existing synthetic test anchors:** [tests/test_monthly_report_contents_review.py](https://github.com/evanroden/msapo-generator/blob/4b74c799ac97df4dceda3e68ff7f4654ebb9edd4/tests/test_monthly_report_contents_review.py) — `test_selected_design_version_controls_notice_not_latest_master`; [tests/test_monthly_master_readonly.py](https://github.com/evanroden/msapo-generator/blob/4b74c799ac97df4dceda3e68ff7f4654ebb9edd4/tests/test_monthly_master_readonly.py) — `test_installed_master_download_is_exact_and_read_only`.

**Decision evidence:** [owner_intake](https://github.com/evanroden/msapo-generator/issues/470#issuecomment-7246991453) — Owner decision 28 November 2026: exact design of each section is reusable across all reports for all contracts. [owner_intake](https://github.com/evanroden/msapo-generator/issues/470#issuecomment-7264455377) — Owner decision 29 November 2026 (Q4): reports must not deviate from the planned design; asset managers may edit the downloaded final product outside the tool, and neither is explained or listed in the tool. Anyone may install a new design version; access to the tool is already regulated in Azure.

- No per-report design variant mechanism exists. Reports must not deviate from the installed design (owner decision 29 November 2026, Q4).
- Installing a new design version is a separate release action; anyone may do it — access to the tool is already regulated in Azure (owner decision 29 November 2026).
- Asset managers may edit the downloaded final product outside the tool; neither the no-deviation rule nor that edit path is explained or listed in the tool.

**Open choices:** None. Reports must not deviate from the planned design (owner decision 29 November 2026, Q4); anyone may install a new design version.

### cover_photo

**Report cover photograph.** The ordinary Change cover photograph flow changes the report's photo slot. Replacement preserves review only when the exact selected artwork remains unchanged; a new choice receives its own review state. No cover photograph sets source to Omit while retaining its asset references. Rollover retains the non-monthly photo block; it does not publish a shared photo master or rewrite earlier report versions.

**Boundary:** Generally the same for all sites in a contract — usually a picture of the administration building for the entire contract; shown once. Not the same across different contracts. A photograph is not a logo. Retaining a prior photo does not establish that it depicts newly completed work.

**Code:** [app/monthly_report_cover_ui.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_cover_ui.py) — `replace_cover_picture`, `render_cover_photograph`; [app/monthly_report_setup.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_setup.py) — `new_month_draft`.

**Existing synthetic test anchors:** [tests/test_monthly_report_cover_photo_omission.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/tests/test_monthly_report_cover_photo_omission.py) — `test_no_photo_preserves_already_omitted_retained_assets_or_genuinely_cleared_photo`, `test_same_source_photo_reselection_cannot_resurrect_report_omission`.

**Decision evidence:** [owner_intake](https://github.com/evanroden/msapo-generator/issues/470) — Requests an ownership/carryover decision record; does not approve every proposed rule or authorize migration. [owner_intake](https://github.com/evanroden/msapo-generator/issues/470#issuecomment-7264455377) — Owner decision 29 November 2026: the cover photograph is generally the same for all sites in a contract — usually a picture of the administration building for the entire contract; shown once.

- Starting Report Omit/reinclude text-table repair #687 is merged; its independent review/edit-retention controls do not change the cover-photo source/approval boundary.
- There is no shared photo master; identifying the contract-wide photograph from the uploaded reference report is a standing requirement (see upload identification), not a verified current mechanism.

### workflow_business_hours

**Business-hours outage workflow diagram.** Current workflow standards are contract-scoped. A report save shares what was approved since the version it builds on with the whole contract. It skips unchanged copies, approvals the earlier version already had, and pictures that still wait for a review. Pictures that came with an uploaded report count for that report's own month, and an older month never replaces a newer one. The explicit action publishes at once. Automatic import approvals are never republished by a later save. Publishing checks the current report block, its fingerprint, reviewed pictures, source-page/site admission and the expected standing revision. Defaults fill eligible blank included slots of a new report, optional slots nobody has chosen for the site yet, and parts an uploaded report never mentioned. Saved and recovered reports are never changed. A new month takes the current version in place of an unchanged copy (follow_contract); what the report added or changed itself, and a part it omits, stay. Explicit Use replaces pictures while preserving adjacent notes/tables. Legacy adoption requires matching recorded origin contract, an exact review receipt and a recheck under lock; adoption alone does not replace current report pages.

**Boundary:** Contract isolation is an explicit requirement. Current code implements it; legacy global records are read-only adoption candidates, not active global defaults.

**Code:** [app/monthly_report_workflow_standards.py](https://github.com/evanroden/msapo-generator/blob/main/app/monthly_report_workflow_standards.py) — `load_standards`, `save_standard`, `apply_defaults`, `use_standard`, `legacy_candidate`, `legacy_review_receipt`, `adopt_legacy`, `publish_reviewed_workflows`, `follow_contract`.

**Existing synthetic test anchors:** [tests/test_monthly_report_contract_workflows.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/tests/test_monthly_report_contract_workflows.py) — `test_foreign_legacy_default_is_not_applied`, `test_own_legacy_default_requires_explicit_adoption`, `test_explicit_empty_omission_is_never_refilled`; [tests/test_monthly_report_workflow_source_guards.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/tests/test_monthly_report_workflow_source_guards.py) — `test_publication_rechecks_source_page_consent`; [tests/test_1637_contract_role_reuse.py](https://github.com/evanroden/msapo-generator/blob/main/tests/test_1637_contract_role_reuse.py) — `test_saving_an_unchanged_report_again_keeps_what_another_site_approved_since`, `test_a_new_month_takes_the_current_version_in_place_of_an_unchanged_copy`, `test_a_new_month_keeps_what_the_site_decided_itself`.

**Decision evidence:** [owner_intake](https://github.com/evanroden/msapo-generator/issues/470) — Requests an ownership/carryover decision record; does not approve every proposed rule or authorize migration. [owner_intake](https://github.com/evanroden/msapo-generator/issues/474) — Requires contract-specific diagrams, deliberate legacy adoption and preservation of report/site content. [owner_intake](https://github.com/evanroden/msapo-generator/issues/1637) — Asks to reuse approved organization pages for another site and month of the same contract without a new upload, while saved reports stay as they were.

- The narrow independent-artifact legacy route does not recover missing original source-page history or validate that lost approval. Current UI states this limitation.
- A reopened report keeps the procedure it was saved with. Only the start of a new month refreshes an unchanged copy; adopting newer titled diagrams from imported reports without a review stays off by default.

### workflow_after_hours

**After-hours outage workflow diagram.** Current workflow standards are contract-scoped. A report save shares what was approved since the version it builds on with the whole contract. It skips unchanged copies, approvals the earlier version already had, and pictures that still wait for a review. Pictures that came with an uploaded report count for that report's own month, and an older month never replaces a newer one. The explicit action publishes at once. Automatic import approvals are never republished by a later save. Publishing checks the current report block, its fingerprint, reviewed pictures, source-page/site admission and the expected standing revision. Defaults fill eligible blank included slots of a new report, optional slots nobody has chosen for the site yet, and parts an uploaded report never mentioned. Saved and recovered reports are never changed. A new month takes the current version in place of an unchanged copy (follow_contract); what the report added or changed itself, and a part it omits, stay. Explicit Use replaces pictures while preserving adjacent notes/tables. Legacy adoption requires matching recorded origin contract, an exact review receipt and a recheck under lock; adoption alone does not replace current report pages.

**Boundary:** Contract isolation is an explicit requirement. Current code implements it; legacy global records are read-only adoption candidates, not active global defaults.

**Code:** [app/monthly_report_workflow_standards.py](https://github.com/evanroden/msapo-generator/blob/main/app/monthly_report_workflow_standards.py) — `load_standards`, `save_standard`, `apply_defaults`, `use_standard`, `legacy_candidate`, `legacy_review_receipt`, `adopt_legacy`, `publish_reviewed_workflows`, `follow_contract`.

**Existing synthetic test anchors:** [tests/test_monthly_report_contract_workflows.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/tests/test_monthly_report_contract_workflows.py) — `test_foreign_legacy_default_is_not_applied`, `test_own_legacy_default_requires_explicit_adoption`, `test_explicit_empty_omission_is_never_refilled`; [tests/test_monthly_report_workflow_source_guards.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/tests/test_monthly_report_workflow_source_guards.py) — `test_publication_rechecks_source_page_consent`; [tests/test_1637_contract_role_reuse.py](https://github.com/evanroden/msapo-generator/blob/main/tests/test_1637_contract_role_reuse.py) — `test_saving_an_unchanged_report_again_keeps_what_another_site_approved_since`, `test_a_new_month_takes_the_current_version_in_place_of_an_unchanged_copy`, `test_a_new_month_keeps_what_the_site_decided_itself`.

**Decision evidence:** [owner_intake](https://github.com/evanroden/msapo-generator/issues/470) — Requests an ownership/carryover decision record; does not approve every proposed rule or authorize migration. [owner_intake](https://github.com/evanroden/msapo-generator/issues/474) — Requires contract-specific diagrams, deliberate legacy adoption and preservation of report/site content. [owner_intake](https://github.com/evanroden/msapo-generator/issues/1637) — Asks to reuse approved organization pages for another site and month of the same contract without a new upload, while saved reports stay as they were.

- The narrow independent-artifact legacy route does not recover missing original source-page history or validate that lost approval. Current UI states this limitation.
- A reopened report keeps the procedure it was saved with. Only the start of a new month refreshes an unchanged copy; adopting newer titled diagrams from imported reports without a review stays off by default.

### section_selection

**Which sections should be selected (contract section set).** A report draft's sections are seeded from default_sections, the complete skeleton, and library profiles override those definitions; included_sections filters the draft's own sections for output. A report-level omission is protected and does not change the contract set.

**Boundary:** Each new report in the contract starts with the contract's selected sections. A report-level omission does not change the contract set or any other report. Anyone may change a report's section set; the tool remembers that report's set going forward.

**Code:** [app/monthly_report_model.py](https://github.com/evanroden/msapo-generator/blob/4b74c799ac97df4dceda3e68ff7f4654ebb9edd4/app/monthly_report_model.py) — `default_sections`, `included_sections`.

**Existing synthetic test anchors:** [tests/test_monthly_report.py](https://github.com/evanroden/msapo-generator/blob/4b74c799ac97df4dceda3e68ff7f4654ebb9edd4/tests/test_monthly_report.py) — `test_skeleton_order_and_renumbering`.

**Decision evidence:** [owner_intake](https://github.com/evanroden/msapo-generator/issues/470#issuecomment-7246991453) — Owner decision 28 November 2026: which sections should be selected is reusable across all reports for the entire contract. [owner_intake](https://github.com/evanroden/msapo-generator/issues/470#issuecomment-7264455377) — Owner decision 29 November 2026 (Q3): anyone can change the set of sections included in a report; the tool remembers which sections are included in that report going forward; the tool recognizes and implements which sections were selected or not included when the reference report is uploaded. A change does not affect other contracts' reports, other sites' reports on the same contract, or previously submitted reports.

- Whether a contract profile revision exists and how it is checked is still open.
- Recognizing and implementing the reference report's section selection on upload is a standing owner requirement (Q3, 29 November 2026); whether current main already does this is unverified.

**Open choices:** None. Anyone can change the set of sections included in a report; the tool remembers which sections are included in that report going forward (owner decision 29 November 2026, Q3).

### org_chart

**Organizational chart / site structure.** Charts have a contract store with immutable revisions. A report save shares what was approved since the version it builds on with the whole contract. It skips unchanged copies, approvals the earlier version already had, and pictures that still wait for a review. Pictures that came with an uploaded report count for that report's own month, and an older month never replaces a newer one. The explicit action publishes at once. selected_default returns the contract chart; a single-site entry from before this rule is used only by its own site and only until a contract chart exists. Publication requires an exact current chart, confirmed actor, source-page/artwork review and expected revision. Defaulting fills a new report, including a part an uploaded report never mentioned, and preserves authored, omitted and excluded copies, with a narrow exception for a just-copied profile fallback. Saved and recovered reports are never changed. A new month takes the current version in place of an unchanged copy (follow_contract); what the report added or changed itself, and a part it omits, stay.

**Boundary:** An approved chart serves every site of the contract. A combined-site report uses the contract chart and does not guess one site's chart.

**Code:** [app/monthly_report_org_chart_defaults.py](https://github.com/evanroden/msapo-generator/blob/main/app/monthly_report_org_chart_defaults.py) — `selected_default`, `save_default`, `use_default`, `apply_defaults`, `publish_reviewed_picture`, `follow_contract`.

**Existing synthetic test anchors:** [tests/test_monthly_report_org_chart_defaults.py](https://github.com/evanroden/msapo-generator/blob/main/tests/test_monthly_report_org_chart_defaults.py) — `test_contract_chart_wins_for_all_sites_and_no_cross_contract`, `test_explicit_refresh_preserves_notes_and_rollover_snapshot`, `test_legacy_profile_seed_precedence_preserves_explicit_report_choices`; [tests/test_1637_contract_role_reuse.py](https://github.com/evanroden/msapo-generator/blob/main/tests/test_1637_contract_role_reuse.py) — `test_saving_an_unchanged_report_again_keeps_what_another_site_approved_since`, `test_an_unchanged_copy_of_a_chart_made_of_boxes_is_not_published_again`, `test_a_new_month_takes_the_current_version_in_place_of_an_unchanged_copy`; [tests/test_monthly_organization_artwork_journey.py](https://github.com/evanroden/msapo-generator/blob/main/tests/test_monthly_organization_artwork_journey.py) — `test_an_uploaded_report_counts_for_its_own_month`, `test_the_save_button_shares_only_what_that_save_approved`.

**Decision evidence:** [owner_intake](https://github.com/evanroden/msapo-generator/issues/470) — Requests an ownership/carryover decision record; does not approve every proposed rule or authorize migration. [owner_intake](https://github.com/evanroden/msapo-generator/issues/474) — Requires organization/workflow uploads to retain their intended contract/site scope. [owner_intake](https://github.com/evanroden/msapo-generator/issues/1637) — Asks to reuse approved organization pages for another site and month of the same contract without a new upload, while saved reports stay as they were. [implementation_record](https://github.com/evanroden/msapo-generator/pull/1766) — Records the owner decision of 29 December 2026: an approved organization chart or contact page picture is saved for the entire contract, all sites and reports going forward.

- Approving a chart in a report is what makes it the contract chart. Nothing is inferred from a filename or an appearance, and an upload that nobody has reviewed is never shared.

### facility_contacts

**Facility contacts and contract contact directory.** Directory defaults reuse known contacts for exact selected-site bindings when the named editor and empty-copy guards allow it. automatically_keep_directory_contact_edits can persist a narrowly verified Library-copy edit without another shared-save button: it checks historical rows/bindings, excludes contract-wide rewrites and ordinary additions/removals/reorders, and rejects same-site conflicts while preserving other sites. Explicit add intent has separate checks. refresh_directory_contacts can update an unchanged working copy from newer standing records; it does not rewrite historical snapshot bytes. A contact page that is a picture is stored apart from the directory and follows the rules of the organization chart: a report save shares an approved one with the whole contract, and a new month takes the current version in place of an unchanged copy. It is never placed beside a site's own contact table.

**Boundary:** Do not apply subcontractor promotion rules to this existing facility-directory mechanism. Saved report history stays distinct from refreshed working copies. Directory refresh and narrow auto-keep stay exactly as observed (owner decision 29 November 2026, Q5); the matrix is not frozen once set.

**Code:** [app/monthly_report_directory.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_directory.py) — `contact_block`, `apply_defaults`, `automatically_keep_directory_contact_edits`, `refresh_directory_contacts`, `save_directory`; [app/monthly_report_org_chart_defaults.py](https://github.com/evanroden/msapo-generator/blob/main/app/monthly_report_org_chart_defaults.py) — `publish_reviewed_picture`, `follow_contract`.

**Existing synthetic test anchors:** [tests/test_monthly_report_contact_auto_scope.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/tests/test_monthly_report_contact_auto_scope.py) — `test_auto_contact_edit_updates_only_intended_site_and_preserves_old_report`, `test_report_only_or_unmatched_contact_is_not_promoted`, `test_same_site_conflict_rejects_old_write_without_changing_history`; [tests/test_monthly_report_contact_refresh.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/tests/test_monthly_report_contact_refresh.py) — `test_refresh_never_rewrites_historical_snapshot_bytes`; [tests/test_1637_contract_role_reuse.py](https://github.com/evanroden/msapo-generator/blob/main/tests/test_1637_contract_role_reuse.py) — `test_a_sites_contact_table_is_never_printed_beside_the_contracts_picture`; [tests/test_monthly_organization_artwork_journey.py](https://github.com/evanroden/msapo-generator/blob/main/tests/test_monthly_organization_artwork_journey.py) — `test_one_press_takes_the_contracts_contact_page`.

**Decision evidence:** [owner_intake](https://github.com/evanroden/msapo-generator/issues/470) — Requests an ownership/carryover decision record; does not approve every proposed rule or authorize migration. [owner_intake](https://github.com/evanroden/msapo-generator/issues/470#issuecomment-7264455377) — Owner decision 29 November 2026 (Q5): keep the directory refresh and narrow auto-keep paths exactly as observed under Tier 3; the report's contact matrix is not frozen once set. [implementation_record](https://github.com/evanroden/msapo-generator/pull/1766) — Records the owner decision of 29 December 2026: an approved organization chart or contact page picture is saved for the entire contract, all sites and reports going forward.

- Not every contact edit is report-only, and not every edit qualifies for automatic keeping. Contract-wide contact administration remains a separate directory action.
- Direct-contact shortcut #693 is merged; literal-label PR #691 remains separate pending review. Neither changes the verified directory keeping/persistence policy.

### thermal_capacity

**Thermal capacity: site, plant and service values.** Capacity already uses contract storage with explicit row-level site_keys and revisioned history. Safe first-fill rows can be persisted automatically when the existing UI has resolved site matches, a named actor, no unverified image and no duplicate identity; browsing alone is not a save. Corrections to existing reusable values require the existing reviewed update action. capacity_block filters rows to selected sites, resolve_capacity fills only empty non-Omit content, and can_refresh_capacity permits an empty non-Omit block or an unchanged pinned copy.

**Boundary:** Owner decision 28 November 2026 (issue #470): thermal capacity is reusable across all reports for the entire contract. Values stay site-keyed: every report shows all sites' numbers, with the relevant row or rows highlighted. Preserve site, plant/service, units, NR, blanks and zero.

**Code:** [app/monthly_report_capacity.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_capacity.py) — `first_fill_tables`, `save_capacity`, `capacity_block`, `resolve_capacity`, `can_refresh_capacity`; [app/monthly_report_capacity_ui.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_capacity_ui.py) — `render_capacity`, `_render_capacity_source`.

**Existing synthetic test anchors:** [tests/test_monthly_report_capacity.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/tests/test_monthly_report_capacity.py) — `test_existing_snapshot_and_manual_content_never_autofollow_shared_updates`, `test_unknown_or_ambiguous_site_cannot_be_shared`; [tests/test_monthly_report_capacity_first_fill.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/tests/test_monthly_report_capacity_first_fill.py) — `test_first_fill_accepts_only_missing_sites_and_preserves_nr`.

**Decision evidence:** [owner_intake](https://github.com/evanroden/msapo-generator/issues/470) — Requests an ownership/carryover decision record; does not approve every proposed rule or authorize migration. [owner_intake](https://github.com/evanroden/msapo-generator/issues/470#issuecomment-7246991453) — Owner decision 28 November 2026: thermal capacity is reusable across all reports for the entire contract; values stay site-keyed and every report shows all sites' numbers with the relevant row or rows highlighted. [owner_intake](https://github.com/evanroden/msapo-generator/issues/287) — Explicitly permits unambiguous first fill at its proper scope, with conflict-aware updates and zero browsing/layout writes.

- This record does not authorize copying USH numerical assumptions to Unity Hospital or changing current first-fill/correction behavior.
- The broader sharing decision is resolved by the owner's 28 November 2026 decision; the current-mechanism paragraph states what the existing UI actually does. Displaying all sites' numbers with the relevant row or rows highlighted is the decided presentation; values remain site-keyed.

**Open choices:** None for the sharing decision. Any change to which capacity rows a report shows needs a new owner decision.

### subcontractor_contacts

**Subcontractor roster and status / preferred subcontractors by work area.** The roster store (from #686, reconciled with the Tier 3 assignment on 5 December 2026) provides an independently versioned store with explicit reviewed-row publication, site validation, revision guards and a report-scoped Use action. Publication binds to exactly the publishing report's site set, and reuse requires the same site set; contract-wide publication is refused. Entries saved contract-wide before the per-report rule stay readable and usable, labeled legacy, until each site set publishes its own. The ordinary report contact editor, imported grouped trades, untouched original pages and saved report history remain separate. Roster application never silently edits an existing report or moves source-page approvals.

**Boundary:** Roster and status are the same table (owner decision 29 November 2026). The table is the standing record (the MSA checkbox is the agreement fact); the month's service facts are the Tier 4 subcontractor reports. Report-only edits and source-page imagery never silently publish. Facility-directory automatic keeping remains a separate mechanism. The mechanism now matches the Tier 3 assignment: publication binds to the publishing report's site set and reuse requires that exact site set, so no roster crosses to a report covering different sites. A report that already applied a roster keeps its own table regardless of later store changes, so the tightening loses no saved report content.

**Code:** [app/monthly_report_vendor_groups.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_vendor_groups.py) — `grouped_vendor_contacts`; [app/monthly_report_visual_ui.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_visual_ui.py) — `edit_contacts`; [app/monthly_report_library.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_library.py) — `save_snapshot`; [app/monthly_report_setup.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_setup.py) — `new_month_draft`; [app/monthly_report_subcontractor_roster.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_subcontractor_roster.py) — `load_rosters`, `save_roster`, `eligible_rosters`, `apply_roster`; [app/monthly_report_subcontractor_roster_ui.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_subcontractor_roster_ui.py) — `render_subcontractor_roster`.

**Existing synthetic test anchors:** [tests/test_monthly_report_vendor_group_bands.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/tests/test_monthly_report_vendor_group_bands.py) — `test_auto_import_and_generic_word_output_preserve_exact_contacts`, `test_manual_ui_grouped_save_reopens_without_changing_adjacent_edits`; [tests/test_monthly_report_subcontractor_roster.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/tests/test_monthly_report_subcontractor_roster.py) — `test_two_sites_and_contracts_have_independent_approved_rosters`, `test_contract_wide_publication_is_refused_and_legacy_entries_stay_usable`, `test_legacy_contract_wide_roster_is_superseded_by_exact_site_set`, `test_report_only_manual_override_and_vendor_picture_are_preserved`, `test_conflict_preserves_newer_scope_and_immutable_history`.

**Decision evidence:** [owner_intake](https://github.com/evanroden/msapo-generator/issues/470) — Requests an ownership/carryover decision record; does not approve every proposed rule or authorize migration. [owner_intake](https://github.com/evanroden/msapo-generator/issues/488) — Requests contract-level subcontractor reuse while separating report-only changes from explicit master updates. [implementation_record](https://github.com/evanroden/msapo-generator/pull/686) — Merged #686 implements explicit contract-scoped roster publication and selective reuse; this records code behavior, not broad policy signoff. [owner_intake](https://github.com/evanroden/msapo-generator/issues/470#issuecomment-7264455377) — Owner decision 29 November 2026 (Q6): effective dates and publisher authority are not necessary. Roster and status are the same table: preferred subcontractors by work area type, with contact name, email and phone number, and a checkbox for whether ENFRA has an active MSA with them.

- Roster APIs and report UI are merged, but genuine served/published acceptance remains separate; import alone is never roster approval.
- The publishing report's site set is the roster's scope; contract-wide publication is refused. Entries saved contract-wide before the per-report rule remain readable and usable (labeled legacy) until each site set publishes its own. No historical report, page receipt or original source bytes are migrated to the roster.

**Open choices:** None. Roster and status are the same table (owner decision 29 November 2026, Q6); effective dates and publisher authority are not necessary.

### capital_renewal

**Priority capital renewal recommendations.** Capital report/profile content and the merged exact-source replay guard remain distinct from the merged #684 Capital master API. The API supports explicit approval under contract revision checks, immutable row identity, selected-site overrides, report pinning and financial/date rejection; it cannot silently migrate or alter saved reports. An ordinary user-facing editor approval/replacement flow is not supplied by #684. The general Starting Report Omit-reversal edit-retention repair #687 is also merged.

**Boundary:** The #544 Capital replay guard and #687 Starting Report omission correction are merged. #684 adds an independently versioned, explicitly approved Capital master API with site overrides and financial controls. No separate editor approval flow is needed: capital items are saved and used from the uploaded reference report, and anyone may do it (owner decision 29 November 2026, Q7).

**Code:** [app/monthly_report_start_replay.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_start_replay.py) — `_guard_carried_capital_tables`, `merge_starting_drafts`; [app/monthly_report_setup.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_setup.py) — `new_month_draft`; [app/monthly_report_library.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_library.py) — `save_snapshot`; [app/monthly_report_capital_master.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_capital_master.py) — `load_capital_master`, `save_capital_master`, `select_capital`, `capital_report_block`.

**Existing synthetic test anchors:** [tests/test_monthly_report_capital_source_replay.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/tests/test_monthly_report_capital_source_replay.py) — `test_reimport_keeps_explicit_report_omission`, `test_first_import_snapshot_reopen_and_two_rollovers_keep_current_values`; [tests/test_monthly_report_capital_master.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/tests/test_monthly_report_capital_master.py) — `test_explicit_confirm_expected_revision_and_immutable_history`, `test_report_only_edits_omission_and_history_never_advance_contract_master`, `test_financial_fields_in_master_are_blocked_before_report_inclusion`.

**Decision evidence:** [owner_intake](https://github.com/evanroden/msapo-generator/issues/470) — Requests an ownership/carryover decision record; does not approve every proposed rule or authorize migration. [owner_intake](https://github.com/evanroden/msapo-generator/issues/492) — Requests contract/site reuse of Capital recommendations. [implementation_record](https://github.com/evanroden/msapo-generator/issues/492#issuecomment-6476804503) — Confirms #544's narrow replay repair was merged while contract-wide reuse remained open. [implementation_record](https://github.com/evanroden/msapo-generator/pull/684) — Merged #684 supplies a revisioned, site-scoped approval/selection API; a user-facing master editor remains outside that PR. [owner_intake](https://github.com/evanroden/msapo-generator/issues/470#issuecomment-7264455377) — Owner decision 29 November 2026 (Q7): capital items are saved and used from the uploaded reference report. Anyone can do anything in the tool — never worry about people having "approval" for changes, since access to the tool is already regulated in Azure.

- The Capital master API exists, but served output acceptance has not been established by #684.
- #687 protects the general Starting Report omission reversal, but these mechanisms do not bypass source, site, financial or review gates.
- Capital items are saved and used from the uploaded reference report; anyone may do it (owner decision 29 November 2026, Q7). No separate editor approval workflow and no publisher authority are needed.

**Open choices:** None. Capital items are saved and used from the uploaded reference report (owner decision 29 November 2026, Q7).

### proposals

**Pending and declined proposal items.** Proposal normalization and carryover use source table decisions, existing row identities and saved manual choices. seed_followups retains included proposal context, distinguishes Pending from Declined and avoids treating a manually edited scope phrase as a new status. Report saves use their own revision/history. There is no separate standing proposal-status master in this path; a carried proposal remains historical context rather than a new-month event. A new month starts as "None"; earlier proposals return only through the editor's explicit carry-over (owner decision 29 December 2026, #1639).

**Boundary:** Pending, Declined, unknown and deliberately omitted are different states. Source or scope wording alone does not decide status.

**Code:** [app/monthly_report_followups.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_followups.py) — `normalize_proposal`, `seed_followups`, `output_followups`; [app/monthly_report_library.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_library.py) — `save_snapshot`.

**Existing synthetic test anchors:** [tests/test_monthly_report_proposal_table_carryover.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/tests/test_monthly_report_proposal_table_carryover.py) — `test_missing_or_unresolved_decision_is_not_inferred_from_other_fields`, `test_actual_import_reopen_manual_edit_reimport_and_two_rollovers`.

**Decision evidence:** [owner_intake](https://github.com/evanroden/msapo-generator/issues/470) — Requests an ownership/carryover decision record; does not approve every proposed rule or authorize migration.

- Omission from one report is not a contract decision to decline or permanently delete the proposal. Existing pricing and source-review gates still apply.

### issues

**Open equipment issues and evidence/update status.** canonical_issues reconciles report issue cards and followups; rollover retains unresolved issue context and its backing evidence. seed_followups applies its existing next-month inclusion rules and clears review state, while current-period confirmation gates a carried Updated claim. Therefore an issue omitted in one report is not necessarily permanently suppressed in future months, and report-only Clear is not resolution. Earlier saved report versions remain unchanged.

**Boundary:** Unresolved issues and evidence can persist as history. Neither old evidence nor a carried status proves new work this month.

**Code:** [app/monthly_report_issues.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_issues.py) — `canonical_issues`, `issue_visibility`, `clear_issues`; [app/monthly_report_followups.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_followups.py) — `seed_followups`, `needs_issue_period_confirmation`; [app/monthly_report_setup.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_setup.py) — `new_month_draft`.

**Existing synthetic test anchors:** [tests/test_monthly_report_issue_carry.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/tests/test_monthly_report_issue_carry.py) — `test_rollover_keeps_evidence_but_requires_current_confirmation_for_an_updated_claim`, `test_explicit_no_issue_declaration_does_not_become_a_followup`.

**Decision evidence:** [owner_intake](https://github.com/evanroden/msapo-generator/issues/470) — Requests an ownership/carryover decision record; does not approve every proposed rule or authorize migration. [owner_intake](https://github.com/evanroden/msapo-generator/issues/281) — Requires truthful historical issue evidence and current-period claims across rollover.

- Do not promise that every omission persists identically through every future issue rollover; the documented current seed rules and resolution state determine that behavior.

### training_requirements

**Standing staff training requirements / annual status matrix.** Annual matrices use training:matrix:v2:YYYY; legacy training:matrix:v1 remains year-unrecorded. Fresh reports seed exact-year selected-site rows or safely reset earlier statuses. #715 validates each site's requirement heading identity and combines equal case/whitespace titles without merging different people/sites or losing statuses; a pinned report retains its selected year. Requirements grid/Add requirement/explicit Start YEAR write selected-site/year standing data under revision checks, and #762 captures pending grid changes before adding a new requirement. Monthly notes and sessions remain report-only; no universal extra shared-Save step exists.

**Boundary:** Annual matrix year identity is explicit. #715 joins cross-site requirement columns only by normalized case/whitespace identity, preserving per-site status, original column spelling and site scope; #762 captures delivered grid edits before Add requirement changes the schema.

**Code:** [app/monthly_report_training.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_training.py) — `matrix_for_year`, `save_training`, `seed_matrix`, `new_month_training`; [app/monthly_report_training_ui.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_training_ui.py) — `_requirements_year`, `render_training`; [app/monthly_report_training.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_training.py) — `_requirement_key`, `_requirement_columns`.

**Existing synthetic test anchors:** [tests/test_monthly_report_training_years.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/tests/test_monthly_report_training_years.py) — `test_shared_year_save_retains_legacy_and_other_years`, `test_explicit_new_year_resets_recorded_status_but_keeps_blank`, `test_annual_snapshot_omission_and_double_rollover_remain_truthful`; [tests/test_training_requirement_identity.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/tests/test_training_requirement_identity.py) — `test_independent_valid_site_saves_share_requirement_identity`, `test_each_person_site_status_and_missing_course_remains_independent`; [tests/test_training_requirement_add_capture.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/tests/test_training_requirement_add_capture.py) — `test_public_storage_add_preserves_real_standing_report_history_and_word`, `test_failed_add_keeps_visible_grid_and_retry_without_stale_replay`.

**Decision evidence:** [owner_intake](https://github.com/evanroden/msapo-generator/issues/470) — Requests an ownership/carryover decision record; does not approve every proposed rule or authorize migration. [owner_intake](https://github.com/evanroden/msapo-generator/issues/459) — Requires annual requirements/year identity distinct from completed monthly sessions. [implementation_record](https://github.com/evanroden/msapo-generator/pull/715) — Merged per-site, cross-year Training requirement identity and status preservation. [implementation_record](https://github.com/evanroden/msapo-generator/pull/762) — Merged Add requirement handler captures in-flight grid changes before column keys change.

- #715's normalized heading identity does not authorize punctuation-based aliases or guessed cross-site statuses; ambiguous duplicate headings are rejected.
- #762's Add requirement input capture preserves delivered edits but does not auto-approve imported evidence or substitute for served/browser verification.

### training_events

**Completed training sessions (date, topic, participants, hours).** Completed sessions are independent EVENT_REF report tables. add_event and events_for_period preserve selected report-month scope; new_month_training removes the prior month event table without changing annual requirements or old snapshots. Merged #734 validates source event-site evidence on first import and on restored review receipts; ambiguous or out-of-scope rows cannot become an approved report event without review. A current-year training requirement status does not create a session.

**Boundary:** Completed requirements are not dated sessions. Merged #734 checks explicit source Training event-site columns in both new and restored reviews; ambiguous, foreign and duplicate-heading sites require manual correction or omission rather than silent cross-site inclusion.

**Code:** [app/monthly_report_training.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_training.py) — `add_event`, `events_for_period`, `new_month_training`; [app/monthly_report_library.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_library.py) — `save_snapshot`; [app/monthly_report_training_import.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_training_import.py) — `review_training_event_sites`.

**Existing synthetic test anchors:** [tests/test_training_rollover_regressions.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/tests/test_training_rollover_regressions.py) — `test_old_completion_table_is_absent_instead_of_an_anonymous_header`, `test_two_saved_rollovers_do_not_grow_tables_or_rewrite_prior_history`; [tests/test_training_event_site_scope.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/tests/test_training_event_site_scope.py) — `test_public_storage_saved_review_reopen_history_and_word`, `test_old_ready_receipt_is_revalidated_before_current_or_historical_publication`.

**Decision evidence:** [owner_intake](https://github.com/evanroden/msapo-generator/issues/470) — Requests an ownership/carryover decision record; does not approve every proposed rule or authorize migration. [owner_intake](https://github.com/evanroden/msapo-generator/issues/459) — Separates annual requirements from completed sessions. [owner_intake](https://github.com/evanroden/msapo-generator/issues/281) — Requires retained standing Training without carrying old monthly completion as new work. [implementation_record](https://github.com/evanroden/msapo-generator/pull/734) — Merged source-site validation for new and restored Training event reviews.

- #734's site checks cover explicit source-site columns; absent or ambiguous site evidence is never permission to infer foreign attendance.
- Monthly event reset preserves historical records and original source bytes; served and authentic layout acceptance remains separate.

### activity_work_orders

**Current-month work orders, service calls and operational narrative.** CMMS mapping uses explicit selected sites, date/status interpretation and declared coverage; it retains evidence rather than inventing completion or zero counts. Source contribution receipts bind accepted uses to report/site/period facts. new_month_draft clears period-specific output rows while retaining source records still referenced by carried content. It does not publish a reusable current-work master or erase prior snapshots.

**Boundary:** Current-month completion, PM/non-PM counts and zero require their existing evidence/coverage rules, not merely a repeated table.

**Code:** [app/monthly_report_cmms.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_cmms.py) — `map_cmms`; [app/monthly_report_source_scope.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_source_scope.py) — `contribution_receipt`, `included_scope_valid`; [app/monthly_report_setup.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_setup.py) — `new_month_draft`.

**Existing synthetic test anchors:** [tests/test_monthly_report_cmms.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/tests/test_monthly_report_cmms.py) — `test_monthly_service_calls_filter_month_and_status_but_keep_evidence`, `test_zero_only_for_confirmed_complete_history`.

**Decision evidence:** [owner_intake](https://github.com/evanroden/msapo-generator/issues/470) — Requests an ownership/carryover decision record; does not approve every proposed rule or authorize migration. [owner_intake](https://github.com/evanroden/msapo-generator/issues/281) — Requires period provenance and separation of retained history from newly completed work.

- Planned target-month interpretation repair #664 is merged; it does not authorize treating imported planned work as completed current-month activity.
- Generic output reset is not source-byte deletion or permission to relabel retained evidence.

### monthly_attachments

**Scorecards, commissioning, water, vendor, progress photos and other attachments.** prepare_section_pages validates explicit selected pages and destination ownership against current report content, preserves page provenance and applies the existing page-review and size limits. new_month_draft removes period-specific attachment output; issue/proposal evidence and other referenced source context can remain under their own carry rules. Saved report versions and source originals are separate from the new month's selected pages.

**Boundary:** A page belongs to its reviewed source occurrence and destination. Current review, scope, privacy and resource gates remain applicable.

**Code:** [app/monthly_report_section_uploads.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_section_uploads.py) — `prepare_section_pages`, `included_pages`; [app/monthly_report_sources.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_sources.py) — `prepare_pages`; [app/monthly_report_setup.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_setup.py) — `new_month_draft`.

**Existing synthetic test anchors:** [tests/test_monthly_report_section_uploads.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/tests/test_monthly_report_section_uploads.py) — `test_append_only_new_page_preserves_exact_source_provenance`, `test_section_upload_does_not_embed_same_file_elsewhere`, `test_review_and_total_report_limits_remain_enforced`.

**Decision evidence:** [owner_intake](https://github.com/evanroden/msapo-generator/issues/470) — Requests an ownership/carryover decision record; does not approve every proposed rule or authorize migration.

- The separately owned equipment gallery #690 and PDF preparation #669 are not claimed as merged by this record.
- Blank or cleared monthly output does not imply that all source metadata or archived bytes disappeared.

### source_originals

**Imported report, uploaded source file and shared reference shelf.** ingest stores source bytes under the existing profile/contract namespace and records their digest; source_bytes verifies the selected original before use. Saved report references and reviews are separate from those bytes. The shared reference-bundle shelf is a distinct immutable, discoverable no-login testing facility with its existing audience; its user-supplied manifest is not approval to import, adopt a standing default or assign an acceptance scenario. Rollover retains only source records still referenced by carried content and does not perform an archive migration.

**Boundary:** Reference storage is not report approval, tenant ownership assignment or authorization to promote/import content.

**Code:** [app/monthly_report_sources.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_sources.py) — `ingest`, `source_bytes`; [app/monthly_report_shared_source_bundles.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_shared_source_bundles.py) — `validate_reference_archive`, `SharedSourceBundles.upload`, `SharedSourceBundles.download`; [app/monthly_report_setup.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_setup.py) — `new_month_draft`.

**Existing synthetic test anchors:** [tests/test_monthly_report_sources.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/tests/test_monthly_report_sources.py) — `test_integrity_and_unsafe_reference_rejected`; [tests/test_monthly_report_shared_source_bundles.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/tests/test_monthly_report_shared_source_bundles.py) — `test_reference_bundle_roundtrip_dedup_and_new_reader_preserve_immutable_bytes`, `test_changed_disk_bytes_fail_closed_instead_of_being_called_downloaded`.

**Decision evidence:** [owner_intake](https://github.com/evanroden/msapo-generator/issues/470) — Requests an ownership/carryover decision record; does not approve every proposed rule or authorize migration.

- The source shelf is not a newly permissioned private vault; this document adds no authentication or access policy.
- Original preservation does not imply every temporary QA lease is permanent; existing fixture retention and quotas remain unchanged.

## Worked scenarios

Use real contracts **RRH USH + Unity Hospital** (USH, Unity Hospital) and **RRH UMMC** (UMMC), with saved September and October 2026 reports. These are design walkthroughs, not records of browser or production execution. Each scenario distinguishes its desired boundary from what current main can actually do; all three site controls are inspected in the steps or expected outcomes.

### workflows_between_contracts

**Actions**

1. Publish reviewed business-hours and after-hours pictures explicitly for RRH USH + Unity Hospital, then create a fresh eligible October Unity Hospital report.
2. Replace the RRH USH + Unity Hospital approved diagram with a new standing revision; reopen saved September USH and October Unity Hospital reports.
3. Open the October RRH UMMC report without UMMC-approved diagrams, and compare USH/Unity Hospital against that control.

**Expected boundary**

- Unity Hospital may consume only an approved RRH USH + Unity Hospital version; a fresh eligible report may default without a second per-report publication.
- Existing USH/Unity Hospital saved copies retain their selected version until a distinct permitted report action changes the working copy.
- RRH UMMC does not acquire RRH USH + Unity Hospital diagrams. Any legacy candidate needs same-contract review/adoption; adoption is separate from Use.

**Current main**

- These contract-scoping, omission and revision mechanisms are implemented on audited main.
- Saved and recovered reports keep the version they were saved with. A new month takes the contract's current version only in place of an unchanged copy.

**Pending or decisions:** Real native/served and genuine output acceptance is separate from these code/test anchors.

**Anchors:** [app/monthly_report_workflow_standards.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_workflow_standards.py) — `save_standard`, `apply_defaults`, `use_standard`, `adopt_legacy`; [tests/test_monthly_report_contract_workflows.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/tests/test_monthly_report_contract_workflows.py) — `test_foreign_legacy_default_is_not_applied`.

### report_only_contact_correction

**Actions**

1. Save September reports for USH, Unity Hospital and UMMC; create October working copies using their own directory scopes.
2. Edit the USH report's manually authored or unproved report contact table; separately edit an exact verified Library-backed Unity Hospital site contact.
3. Reload the USH/Unity Hospital working copies and all three September snapshots; inspect the UMMC directory and October report.

**Expected boundary**

- The unproved USH edit remains report-only; it is not authority to reassign or delete standing people.
- The qualifying Unity Hospital edit can update only its verified shared site, without a separate shared-save button; a same-site intervening edit conflicts.
- All September snapshots and the UMMC site remain unchanged; an unchanged eligible RRH USH + Unity Hospital working copy may refresh, while an authored override remains intact.

**Current main**

- Current directory behavior deliberately distinguishes report-only edits from narrowly qualified automatic keeping.
- Historical snapshot bytes are not rewritten by working-copy refresh.

**Pending or decisions:** No additional policy decision is introduced for this narrow existing mechanism.

**Anchors:** [app/monthly_report_directory.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_directory.py) — `automatically_keep_directory_contact_edits`, `refresh_directory_contacts`; [tests/test_monthly_report_contact_auto_scope.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/tests/test_monthly_report_contact_auto_scope.py) — `test_report_only_or_unmatched_contact_is_not_promoted`, `test_same_site_conflict_rejects_old_write_without_changing_history`.

### vendor_master_promotion

**Actions**

1. Import grouped vendor contacts into the October USH report and correct a contact/status in that report; retain its September snapshot.
2. Inspect a separate Unity Hospital report and the RRH UMMC report; distinguish retained report/profile copies from a saved roster.
3. Explicitly save the RRH USH + Unity Hospital reviewed vendor roster from that report and Use it in the next USH + Unity Hospital report; verify the Unity-only report cannot reuse it (it publishes its own), and no automatic share from the earlier USH import or report-only edits.

**Expected boundary**

- Importing a vendor table or editing the USH report does not itself approve a shared roster.
- A roster saved from the RRH USH + Unity Hospital report can be selected only by reports covering exactly USH + Unity Hospital; Unity-only report edits and deliberate omissions remain intact, while RRH UMMC never inherits RRH USH + Unity Hospital records.
- September USH/Unity Hospital/UMMC versions and their original pages remain retained.

**Current main**

- The roster store provides explicit per-report publication (bound to the publishing report's site set) and report-side Use with exact site-set eligibility, revision guards and immutable report history. Legacy contract-wide entries remain usable until superseded.
- The USH report-only import/correction never advances a saved roster by itself; Unity Hospital and RRH UMMC remain unchanged absent a qualifying explicit action.

**Pending or decisions:** The roster mechanism is reconciled with the Tier 3 assignment (5 December 2026); closed alternative #563 is not combined with it. The matrix does not authorize new cross-site scope or automatic promotion. Roster and status are the same table (owner decision 29 November 2026); genuine served acceptance remains.

**Anchors:** [app/monthly_report_visual_ui.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_visual_ui.py) — `edit_contacts`; [app/monthly_report_vendor_groups.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_vendor_groups.py) — `grouped_vendor_contacts`; [tests/test_monthly_report_vendor_group_bands.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/tests/test_monthly_report_vendor_group_bands.py) — `test_manual_ui_grouped_save_reopens_without_changing_adjacent_edits`; [app/monthly_report_subcontractor_roster.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_subcontractor_roster.py) — `save_roster`, `apply_roster`; [tests/test_monthly_report_subcontractor_roster.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/tests/test_monthly_report_subcontractor_roster.py) — `test_two_sites_and_contracts_have_independent_approved_rosters`.

### capacity_site_partition

**Actions**

1. Read a synthetic USH capacity table with exact site identity and known plant/service/units; allow only the existing qualified first-fill path.
2. Open fresh October Unity Hospital and UMMC reports; compare them with USH and the three saved September snapshots.
3. Review a later USH correction and an intervening Unity Hospital shared revision, using the existing explicit correction/conflict path.

**Expected boundary**

- Safe USH first fill may persist automatically at its proper scope; it does not assign USH numbers to Unity Hospital. Every report shows all sites' numbers, with the relevant row or rows highlighted.
- USH corrections must preserve other sites and fail on stale/shared conflicts; manual or omitted report copies remain distinct.
- RRH UMMC cannot receive RRH USH + Unity Hospital capacity. Historical snapshots and original source values/units remain unchanged.

**Current main**

- The current store, first-fill guards, selected-site filtering and revision checks implement the narrow mechanism.
- Owner decision 28 November 2026: thermal capacity is reusable across all reports for the entire contract; values stay site-keyed, and every report shows all sites' numbers with the relevant row or rows highlighted.

**Pending or decisions:** No broader cross-site value assumption is authorized; any change to which capacity rows a report shows needs a new owner decision.

**Anchors:** [app/monthly_report_capacity.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_capacity.py) — `first_fill_tables`, `save_capacity`, `capacity_block`; [tests/test_monthly_report_capacity.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/tests/test_monthly_report_capacity.py) — `test_updated_steam_preserves_chilled_water_and_other_sites`, `test_existing_snapshot_and_manual_content_never_autofollow_shared_updates`.

### history_and_monthly_facts

**Actions**

1. Save September USH/Unity Hospital/UMMC reports with their own annual requirements, monthly sessions and dated work-order evidence.
2. Create October for all three sites; inspect requirements references separately from completed-session and work-order output.
3. Edit a USH October requirements cell, then inspect the selected shared year/site, Unity Hospital/UMMC standing rows and all September snapshots.

**Expected boundary**

- October does not present September sessions/work-order rows as new completion; original historical reports remain available.
- The exact annual matrix/year can remain pinned, including an older year; an explicit year transition is required to relabel/reset annual requirements.
- The requirements edit is a shared selected-site/year action, not a report-only note; unrelated sites/contracts and prior snapshots remain unchanged.

**Current main**

- Annual references, year-aware shared storage and #715 normalized per-site course identity preserve distinct requirement statuses across sites and years.
- #762 Add requirement captures pending grid changes; #734 validates source event-site identity; monthly EVENT_REF removal and saved history CAS do not delete stored originals.

**Pending or decisions:** Imported arbitrary annual tables and genuine/served output remain separate acceptance; normalized headings or reviewed site evidence do not fabricate a session.

**Anchors:** [app/monthly_report_training.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_training.py) — `save_training`, `new_month_training`; [app/monthly_report_setup.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_setup.py) — `new_month_draft`; [tests/test_monthly_report_training_years.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/tests/test_monthly_report_training_years.py) — `test_year_change_reuses_exact_year_and_keeps_other_sites`; [tests/test_training_rollover_regressions.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/tests/test_training_rollover_regressions.py) — `test_two_saved_rollovers_do_not_grow_tables_or_rewrite_prior_history`; [tests/test_training_requirement_identity.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/tests/test_training_requirement_identity.py) — `test_each_person_site_status_and_missing_course_remains_independent`; [tests/test_training_event_site_scope.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/tests/test_training_event_site_scope.py) — `test_old_ready_receipt_is_revalidated_before_current_or_historical_publication`.

### capital_proposal_revision

**Actions**

1. Save September USH/Unity Hospital/UMMC reports, then correct or omit a carried Capital row in October USH.
2. Reimport its same consumed physical source; separately inspect Pending and Declined proposal rows with source dates.
3. Inspect October Unity Hospital/UMMC and all September snapshots; separately compare an explicitly approved #684 Capital master API version, without treating the report-only correction as a master update.

**Expected boundary**

- The implemented Capital replay guard does not silently revive that consumed corrected/omitted row or append a duplicate.
- Pending, Declined and unknown remain distinct; the report's source history is not a new monthly event.
- Other reports and prior snapshots remain unchanged; no shared Capital master is created by the report correction.

**Current main**

- Merged #544 Capital replay and #687 general Starting Report Omit-reversal edit retention protect report choices, and proposal decisions remain distinct.
- Merged #684 provides revisioned contract/site Capital master API selection; capital items are saved and used from the uploaded reference report (owner decision 29 November 2026, Q7), with no separate editor approval workflow and no automatic migration.

**Pending or decisions:** Capital items are saved and used from the uploaded reference report; anyone may do it (owner decision 29 November 2026, Q7). Independent native/served acceptance remains.

**Anchors:** [app/monthly_report_start_replay.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_start_replay.py) — `_guard_carried_capital_tables`, `merge_starting_drafts`; [app/monthly_report_followups.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_followups.py) — `seed_followups`; [tests/test_monthly_report_capital_source_replay.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/tests/test_monthly_report_capital_source_replay.py) — `test_reimport_keeps_explicit_report_omission`; [tests/test_monthly_report_proposal_table_carryover.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/tests/test_monthly_report_proposal_table_carryover.py) — `test_actual_import_reopen_manual_edit_reimport_and_two_rollovers`; [app/monthly_report_capital_master.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/app/monthly_report_capital_master.py) — `load_capital_master`, `select_capital`; [tests/test_monthly_report_capital_master.py](https://github.com/evanroden/msapo-generator/blob/9cc96e6265fbf0ce40dbacf8d013cdc6b612e549/tests/test_monthly_report_capital_master.py) — `test_report_only_edits_omission_and_history_never_advance_contract_master`.

## Non-destructive migration proposal

This is a plan for separately authorized future work. No inventory of production data or migration has been performed for this document.

1. Inventory records read-only by canonical contract, explicit site, profile, year/month, standing revision and report revision. Keep original hashes, scope/approval receipts, unknown values and explicit exclusions. Separate working-copy state from published history.
2. Preserve current stores and their existing behaviors. The shared ENFRA branding catalog is not a legacy mistake to remove. Legacy global workflow records are already read-only adoption candidates, with an existing origin/receipt review path; never assign a new contract by filename or resemblance.
3. Resolve only the missing policy needed by the particular change. For capacity, broader site applicability is decided (28 November 2026): values stay site-keyed, every report shows all sites' numbers with the relevant row or rows highlighted. For subcontractors, preserve the explicit roster publication/use; roster and status are the same table (owner decision 29 November 2026, Q6), and the mechanism is reconciled with the Tier 3 assignment: publication binds to the publishing report's site set, reuse requires that exact set, and legacy contract-wide entries stay readable until superseded. For Capital, preserve merged #684 approval/selection API; capital items are saved and used from the uploaded reference report (owner decision 29 November 2026, Q7), with no separate editor approval workflow. This matrix chooses no competing implementation.
4. Reuse existing validation, named/confirmed actions, CAS locks, bounded reads and immutable history. Keep source hashes and approval semantics distinct. A failed standing publication must not replace the old head; a report-only operation must not be repurposed as a broader migration.
5. Preserve both versions during compatibility work. Test read/reopen with the supported old and new code, original/asset inventories, pinned reports, reviewed adoption, stale revisions and each site/month boundary. Keep any deliberate data conversion separate from ordinary open, preview and layout.
6. Qualify the final integrated tree before release: synthetic storage/history/conflict checks, native UI delivery, authentic source mapping when authorized, complete Word/PDF output and served reopen/month rollover. Missing or queued evidence stays missing or queued; a specification test is not enforcement or production acceptance.

## Open choices and ownership boundaries

Thermal capacity's broader sharing authority is decided by the owner's 28 November 2026 decision in [#470](https://github.com/evanroden/msapo-generator/issues/470): Tier 2 reuse across all reports for the entire contract, with values site-keyed and every report showing all sites' numbers with the relevant row or rows highlighted. The current site-partitioned first-fill/correction mechanism remains in place for values.

The subcontractor roster store (from [#686](https://github.com/evanroden/msapo-generator/pull/686), reconciled 5 December 2026) provides explicit per-report roster save/use bound to the publishing report's site set; roster and status are the same table and effective dates and publisher authority are not necessary (owner decision 29 November 2026, Q6). Entries saved contract-wide before the per-report rule remain readable and usable until each site set publishes its own. Closed alternative [#563](https://github.com/evanroden/msapo-generator/pull/563) is not combined. Merged [#684](https://github.com/evanroden/msapo-generator/pull/684) provides the contract Capital master API; capital items are saved and used from the uploaded reference report and anyone may do it (owner decision 29 November 2026, Q7). This documentation creates no new authorization.

The general Starting Report Omit/reinclude edit-retention repair [#687](https://github.com/evanroden/msapo-generator/pull/687) is merged. It does not authorize overriding other source, site or output review gates. Other active repairs and the release queue remain separately owned.

## Verification and completion limits

The new ownership tests validate this documentation: complete rows, approved vocabulary, real code/test symbols, evidence links, Markdown/JSON agreement and the distinction between current and proposed behavior. They do not execute the application or grant policy approval.

A separate local support selection on audited main completed **183 existing synthetic tests in 14 modules, with zero skips**, covering workflow source/contract boundaries, annual Training and rollover, directory defaults/automatic keeping/refresh, capacity first fill and history, library snapshots, branding and org-chart defaults. Two expected openpyxl fixture-title warnings occurred. These results support only the tested current mechanisms; they do not turn the six walkthroughs into executed acceptance or cover every row's output and native interaction.

No current-PR hosted result, native browser journey, genuine customer document, live data migration, deployment or owner acceptance is claimed here. Keep #470 and dependent acceptance issues open for their remaining served/output evidence. The 28–29 November 2026 owner decisions and the Q1–Q8 answers are recorded in the policy table and the affected rows; no ownership question remains open. Jamie owns integration, merges and release.
