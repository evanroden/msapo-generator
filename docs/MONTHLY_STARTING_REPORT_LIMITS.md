# Starting Report ingestion limits

This inventory follows the ordinary Starting Report picker through staging,
inspection, optional native-art interpretation, mapping and saving an editable
draft. It describes the code in this checkout, not a promise that every DOCX
under the first limit will pass later checks. Configurable values shown below
are defaults; the original saved report has a separate fixed limit. One MiB is
1,048,576 bytes.

| Stage | Enforced limit or resource | Source | Boundary evidence |
| --- | --- | --- | --- |
| Picker identity and staging | 256 MiB per DOCX for review by default, checked against declared and actual bytes. Saving the original has the lower limit below. Reads use 1 MiB chunks; the received Streamlit upload already occupies memory. | `app/monthly_report_entry_upload.py:33`, `app/monthly_report_import_ui.py:32`, `app/monthly_report_import.py:44` | `tests/test_monthly_report_first_upload_streaming.py::test_digest_enforces_actual_size_when_metadata_understates_it`; `tests/test_monthly_report_starting_limit_boundaries.py::test_staging_counts_actual_upload_bytes_at_each_boundary` |
| ZIP admission | 4,000 parts, 512 MiB expanded in total and 128 MiB per member by default; duplicate paths, encrypted entries and unsafe paths are independently rejected. | `app/monthly_report_import.py:220` | `tests/test_monthly_report_starting_limit_boundaries.py::test_package_part_count_at_each_boundary`; `::test_package_and_review_budgets_at_each_boundary`; `::test_first_picker_reports_expansion_boundary_without_changing_original` |
| ZIP XML admission | 32 MiB per XML or relationships part and 64 MiB across them. | `app/monthly_report_import.py:237` | `tests/test_monthly_report_starting_limit_boundaries.py::test_package_and_review_budgets_at_each_boundary` |
| XML inspection | Per inspected part: maximum depth 100 and 1,000,000 nodes. The complete review allows 6,000 items, 2,000,000 extracted characters and 100,000 table cells. | `app/monthly_report_import.py:751`, `app/monthly_report_import.py:814` | `tests/test_monthly_report_starting_limit_boundaries.py::test_inspection_xml_depth_at_each_boundary`; `::test_inspection_xml_node_count_at_each_boundary`; `::test_package_and_review_budgets_at_each_boundary` |
| Selected picture | A source image member is limited to 30 MiB before it is read for mapping. Normalization rejects an image over 40,000,000 pixels per frame. Raster members over 4 MiB use one CRC-checked temporary file, at most 30 MiB, during normalization. | `app/monthly_report_import.py:1335`, `app/monthly_report_docx.py:71`, `app/ocr.py:57` | `tests/test_monthly_report_starting_limit_boundaries.py::test_imported_picture_member_budget_at_each_boundary`; `::test_imported_picture_pixel_budget_at_each_boundary`; `tests/test_monthly_report_import_image_streaming.py::test_image_staging_failure_keeps_original_unchanged` |
| Selected pictures together | 60 MiB total for distinct normalized assets in one mapping. | `app/monthly_report_import.py:50`, `app/monthly_report_import.py:1425` | `tests/test_monthly_report_starting_limit_boundaries.py::test_selected_normalized_image_budget_at_each_boundary` |
| Optional native-art compatibility view | A separate source cap of 32 MiB, 32 MiB expanded, 20 MiB XML, 16 MiB media, 512 parts, 120,000 XML nodes and depth 64. Geometry and supported-markup checks also apply. A source can pass general import but exceed this narrower view. | `app/monthly_report_compatibility_view.py:40`, `app/monthly_report_compatibility_view.py:46`, `app/monthly_report_compatibility_view.py:674` | `tests/test_monthly_report_starting_limit_boundaries.py::test_artwork_view_package_budgets_at_each_boundary`; `tests/test_monthly_report_intake_budget_diagnostics.py::test_binding_budget_reports_exact_measurement_before_inspection_and_recovers` |
| Save original and draft | The original remains capped at 128 MiB. Stored library metadata defaults to 16 MiB and may be gzip-compressed; decompression defaults to a separate 256 MiB limit. A normalized library asset defaults to 30 MiB and can have a separately configured deployment limit. | `app/monthly_report_upload_limits.py:5`, `app/monthly_report_library.py:31`, `app/monthly_report_library.py:107`, `app/monthly_report_library.py:893` | `tests/test_monthly_report_starting_limit_boundaries.py::test_starting_original_save_limit_at_each_boundary`; `::test_saved_report_metadata_budget_at_each_boundary`; `::test_compressed_report_metadata_still_enforces_decompressed_limit`; `::test_saved_asset_budget_at_each_boundary`; `tests/test_monthly_report_first_upload_streaming.py::test_85mib_ordinary_starting_report_saves_editable_draft_with_bounded_process_memory` |

The three-way boundary tests lower a single configurable limit to the synthetic
fixture's measured size, except for the fixed package-part, XML depth, XML node
and source-picture member limits, which are exercised at their real boundaries.
They do not establish real-report acceptance or whole-service peak memory. The
ordinary staging path also needs enough disk space; a disk failure is not a
fixed per-file admission number. The optional artwork view has additional
shape and provenance rules; passing its byte budgets does not approve artwork.
