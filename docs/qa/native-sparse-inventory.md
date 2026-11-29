# Native sparse-region inventory

Refs #1167, #1083, #304. Inventory only. This packet does not change the report renderer or authorize removal. Base:78aecd1130d49a5576ae1488195b079fff2b6137.

## Reproduce without private data

From the repository root and its supported Python environment:

```sh
PYTHONPATH=. python scripts/qa_native_sparse_inventory.py /tmp/sparse-inventory
python -m pytest -q tests/test_monthly_report_sparse_inventory.py tests/test_monthly_report_native_section_inclusion.py
```

This makes an invented Word source and JSON inventory. No network, accounts, private reports, production drafts or billable reader are used. Output artifacts are local and should not be committed as private-source evidence.

To observe the source with an installed LibreOffice, record the actual version and use a distinct temporary profile:

```sh
libreoffice --version
libreoffice -env:UserInstallation=file:///tmp/sparse-lo-profile --headless --convert-to pdf --outdir /tmp/sparse-inventory /tmp/sparse-inventory/synthetic-sparse-regions.docx
PYTHONPATH=. python scripts/qa_native_sparse_inventory.py /tmp/sparse-inventory /tmp/sparse-inventory/synthetic-sparse-regions.pdf 'ACTUAL VERSION FROM THE PREVIOUS COMMAND'
```

Do not report the placeholder as a measured version. The PDF observer records dimensions, text counts and pixel hashes. It deliberately does not infer source-section/page correspondence or removability. Source inventory leaves renderer and page assignments null. It reports package-part hashes of the synthetic input and verifies input bytes remain unchanged. The source inventory rejects any package whose parts differ from a freshly built fixture, rather than labeling arbitrary input with invented include intent. Source creation refuses to overwrite an existing file. The PDF observer only records the supplied PDF; it does not authenticate its provenance.

## Source controls and observed pixels

All ten physical Word sections are intentionally included. The application's read-only source planner supplies logical ownership separately. The sections share only three logical owners, so physical sections cannot be treated as logical-section IDs.

The following local observations were made with LibreOffice24.2.7.2, build ee3885777aa7032db5a9b65deec9457448a91162. All ten PDF pages were inspected. This is direct conversion of the synthetic source, not ordinary application import/save/reopen/export acceptance. The apparent one-section/one-page correspondence is manually observed for this fixture only.

| Physical section | Source meaning | Local observed page | Disposition |
| --- | --- | --- | --- |
| 1 | Cover and test-only include intent | 1, portrait, visible title | Retain |
| 2 | Selected empty Activity heading | 2, portrait, visible heading | Retain, no omit request |
| 3 | Picture-only divider | 3, portrait, visible navy artwork but no extracted text | Retain artwork |
| 4 | Intentional blank | 4, blank portrait | Retain, intentional inclusion |
| 5 | Named bookmark without visible text | 5, blank portrait | Protect bookmark |
| 6 | REF field targeting that bookmark | 6, blank portrait after field evaluation | Protect reference; blank pixels do not mean absent source field |
| 7 | Genuine narrative in VML textbox | 7, visible narrative and frame | Protect drawing text |
| 8 | Unknown drawing payload | 8, blank portrait | Fail closed, unknown content |
| 9 | Unknown custom XML | 9, blank portrait | Fail closed, unknown content |
| 10 | Populated landscape vendor table | 10, landscape with exact synthetic cells | Retain geometry/content |

The source REF field has cached text, but this local converter displays no reference text after evaluating the empty bookmark. This is a converter observation, not proof the field is disposable or a generator defect.

Rebuild reproducibility is at package-part content level, not ZIP-container byte level. ZIP entry timestamps can change source_sha256 between independent builds; source_sha256 records the particular input file, while package_parts validates the fixture content.

No original report parts or PDF pages are changed by the packet. Package identity, source XML, relationships and byte identity are asserted by tests; no comparison against a modified native report is claimed. Every row has removal_authorized=false.

## Proposed narrow future regression, not implemented

A separate issue should first reproduce a source-owned region that the user explicitly omitted, then demonstrate a residual separator while retaining a later selected region. Its failing test must require immutable original-source/operative ownership agreement, explicit omission, known plain paragraph grammar, and preserved physical section routing. Retained artwork, drawing narrative, bookmarks and cross-references, unknown nodes, populated tables, current manual content and landscape geometry must remain unchanged. Compare every retained package part and PDF page; isolate page-number-only changes.

This fixture does not prove such a residual separator defect. No red test is asserted from selected-empty headings or blank-looking protected controls. A renderer change requires its own bounded issue and review before editing app code. Preview first-useful-page selection stays with #299/#491. Authentic full served acceptance stays with #304. MBCx removal and cover fitting are outside this packet. No original27 completion credit.

## Initial test failure retained

The initial earlier packet run included five inventory tests plus five existing section-inclusion tests:9 passed and1 failed because deep-copying an XML subtree drops unused namespace declarations. The final reproduction command above runs eight inventory tests plus five section-inclusion tests,13 total. The source file and all package-part bytes already matched. The test now compares attached XML serializations before/after as well as unchanged full package bytes. No application behavior or safety guard was relaxed.

An added fail-closed provenance check builds the expected fixture in memory. Its first test run failed the older blanket save spy, which also blocked in-memory serialization. The spy now permits only BytesIO, still rejects every filesystem save, and still verifies exact source bytes. The fixture-provenance check and source-overwrite refusal remain enforced.
