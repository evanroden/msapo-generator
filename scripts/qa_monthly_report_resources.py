"""Synthetic native-report stress probe for a CPU/RAM-capped production image.

The fixture contains large source JPEG frames, as a phone-photo report does.
No customer documents, runtime library, contacts or fonts are exported. This is
resource evidence, not a substitute for the native-layout fidelity regressions.
"""
from __future__ import annotations

from dataclasses import replace
from io import BytesIO
from zipfile import ZipFile
from pathlib import Path
import gc
import hashlib
import json
import logging
import os
import random
import resource
import sys
import tempfile
from threading import Event, Thread
from time import monotonic

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from docx import Document
from docx.shared import Inches
from PIL import Image
import pymupdf


def _memory():
    for directory, limit, used in ((Path('/sys/fs/cgroup'), 'memory.max', 'memory.current'),
                                  (Path('/sys/fs/cgroup/memory'), 'memory.limit_in_bytes', 'memory.usage_in_bytes')):
        try:
            return int((directory / limit).read_text()), int((directory / used).read_text())
        except (OSError, ValueError):
            continue
    return None, None


def _memory_events():
    try:
        return dict((key, int(value)) for key, value in
                    (line.split() for line in Path('/sys/fs/cgroup/memory.events').read_text().splitlines()))
    except (OSError, ValueError):
        return {}


def _current_rss():
    try:
        return next(int(line.split()[1]) * 1024 for line in
                    Path('/proc/self/status').read_text().splitlines() if line.startswith('VmRSS:'))
    except (OSError, ValueError, StopIteration):
        return None


def _fixture(directory):
    from app import monthly_report_designs as designs
    from app.monthly_report_asset_review import approve_all_assets
    from app.monthly_report_import import inspect_docx, read_import_image
    from app.monthly_report_model import BlockSpec, Facility, ReportDraft, ReportPeriod, ReportProfile, ResolvedBlock, SectionSpec

    source = directory / 'synthetic-large-photo-report.docx'
    document = Document()
    document.add_paragraph('Synthetic Resource Site')
    document.add_paragraph('September 2026')
    document.add_paragraph('Prepared by: Synthetic Editor')
    document.add_heading('MONTHLY ACTIVITY SUMMARY', 1)
    document.add_paragraph('Synthetic current inspection completed.')
    document.add_paragraph('Improvement Highlights and Pics')
    for index in range(8):
        # Low-resolution texture enlarged to phone dimensions has a realistic
        # small encoded/large decoded footprint, without allocating pixel lists.
        texture = (Image.frombytes("L", (480, 320),
                random.Random(8811 + index).randbytes(480 * 320)).convert("RGB")
                if os.environ.get("QA_A88_DETERMINISTIC") == "1"
                else Image.effect_noise((480, 320), 24).convert('RGB'))
        texture.paste((40 + index * 18, 95, 130), (index * 30, 25, index * 30 + 30, 100))
        photo = texture.resize((4800, 3200), Image.Resampling.BICUBIC)
        raw = BytesIO()
        photo.save(raw, format='JPEG', quality=86, optimize=False)
        document.add_picture(BytesIO(raw.getvalue()), width=Inches(6.6))
        if index < 7:
            document.add_page_break()
        photo.close(); texture.close()
    # Representative native-master load: ten independent physical data grids
    # coexist with inherited high-resolution source photographs. No actual
    # client artwork, source row, facility or price is used as current data.
    document.add_page_break()
    document.add_heading("PENDING & DECLINED PROPOSALS", 1)
    for index in range(10):
        labels = (("Project Number", "Status", "Technical Notes", "Price")
                  if index % 2 == 0 else
                  ("Facility", "Vendor", "Scope of Work", "Status", "Total Cost"))
        table = document.add_table(rows=2, cols=len(labels))
        for column, label in enumerate(labels):
            table.cell(0, column).text = label
            table.cell(1, column).text = (
                "$77,777.77" if ("Price" in label or "Cost" in label)
                else "SYNTHETIC PREVIOUS REPORT ROW")
    document.save(source)
    del document, raw
    gc.collect()
    profile = ReportProfile('Synthetic Resource Contract', 'synthetic-resource', 'Synthetic Resource Site',
                            (Facility('synthetic', 'Synthetic Resource Site'),))
    profile = designs.install(source, profile, actor='Synthetic Editor', expected_revision=0)
    inspection = inspect_docx(source)
    from app.monthly_report_master_tables import from_inspection
    from app.monthly_report_model import ReportTable
    layouts = [table for table in from_inspection(inspection) if table.slot == "proposals"]
    assert len(layouts) == 10, "Ten distinct native master table positions must be recognized"
    current_tables = []
    for index, table in enumerate(layouts):
        values = {
            "Project Number": f"Q-TEST-{731 + index}",
            "Status": "Pending",
            "Technical Notes": "45 gpm",
            "Facility": "Synthetic Resource Site",
            "Vendor": f"QA-V{index + 1:02d}",
            "Scope of Work": "Inspect invented equipment",
        }
        row = tuple(values.get(label, f"Synthetic detail {index + 1}")
                    for label in table.columns)
        current_tables.append(ReportTable(table.columns, (row,), table.reference))
    assets, refs, images = {}, [], []
    text_refs = []
    for item in inspection.items:
        if item.kind == 'text' and item.text == 'Synthetic current inspection completed.':
            text_refs.append(f'docx:{inspection.sha256}:{item.id}')
        if item.kind != 'image' or item.suggested_slot != 'improvements':
            continue
        image = read_import_image(source, item, line_art=False)
        ref = hashlib.sha256(image.data).hexdigest() + '.' + image.extension
        assets[ref] = image.data
        images.append(ref)
        refs.append(f'docx:{inspection.sha256}:{item.id}')
    assert len(images) == 8
    blocks = (ResolvedBlock('activity_summary', 'This month', text='Synthetic current inspection completed.', references=tuple(text_refs)),
              approve_all_assets(ResolvedBlock('improvements', 'This month', asset_hashes=tuple(images), references=tuple(refs))),
              ResolvedBlock('proposals', 'This month', extra_tables=tuple(current_tables)))
    sections = (SectionSpec('activity', '1', 'Monthly Activity Summary',
                            (BlockSpec('activity_summary', 'rich_text'), BlockSpec('improvements', 'image_grid'))),
                SectionSpec('proposals', '10', 'Pending and Declined Proposals',
                            (BlockSpec('proposals', 'table'),)))
    draft = ReportDraft(profile, ReportPeriod(2026, 9), 'Synthetic Editor', sections, blocks)
    return draft, assets, source.stat().st_size


def _starting_import_photo(seed, size=(4800, 3200)):
    texture = (Image.frombytes("L", (480, 320),
            random.Random(seed).randbytes(480 * 320)).convert("RGB")
            if os.environ.get("QA_A88_DETERMINISTIC") == "1"
            else Image.effect_noise((480, 320), 24).convert('RGB'))
    photo = texture.resize(size, Image.Resampling.BICUBIC)
    raw = BytesIO()
    photo.save(raw, format='JPEG', quality=86, optimize=False)
    photo.close(); texture.close()
    return raw.getvalue()


def _starting_import_fixture(directory, *, monthly_photos=12, photo_size=(4800, 3200)):
    """Media-heavy synthetic starting report for the #462 import stage.

    Standing content (contact table, org chart, two outage workflow
    diagrams with explicit business-hours and after-hours captions)
    populates the new report; monthly activity text and progress
    photos are recorded as not carried over under the hard rule. All
    records invented; no client artwork or data.
    """
    from docx.shared import Inches as _Inches
    from app.monthly_report_model import synthetic_profiles

    profile = synthetic_profiles()[0]
    document = Document()
    document.add_heading(profile.facilities[0].title, 0)
    document.add_paragraph('Monthly Report · September 2026')
    document.add_heading('1 Organizational Chart', 1)
    grid = document.add_table(rows=2, cols=2)
    for row, values in zip(grid.rows, (("Role", "Name"), ("Site lead", "Synthetic Contact"))):
        for cell, value in zip(row.cells, values):
            cell.text = value
    document.add_paragraph('Organization chart').add_run().add_picture(
        BytesIO(_starting_import_photo(9101, photo_size)), width=_Inches(5))
    for caption, seed in (("Outage (Shut-Down) Plan", 9102), ("After-Hours Critical Events Protocol", 9103)):
        paragraph = document.add_paragraph(caption)
        paragraph.add_run().add_picture(BytesIO(_starting_import_photo(seed, photo_size)), width=_Inches(5))
    document.add_heading('2 Monthly Activity Summary', 1)
    document.add_paragraph('September 2026 pump repair completed. CANARY-462-ACT')
    for index in range(monthly_photos):
        document.add_picture(BytesIO(_starting_import_photo(9200 + index, photo_size)), width=_Inches(5))
    source = directory / 'synthetic-media-heavy-starting-report.docx'
    document.save(source)
    del document
    gc.collect()
    return source, profile


def _run_starting_import(source, profile):
    """Full starting-import journey: inspect → analyze → plans → build → draft."""
    from app.monthly_report_import import inspect_docx, imported_draft
    from app.monthly_report_model import ReportPeriod
    from app.monthly_report_start_import import (
        analyze_starting_report, automatic_section_plans, build_starting_import)

    period = ReportPeriod(2026, 10)
    inspection = inspect_docx(source)
    analysis = analyze_starting_report(inspection, profile, period)
    plans = automatic_section_plans(inspection, analysis)
    assert all(plan.get("approved") for plan in plans.values()), (
        "Media-heavy starting fixture must auto-approve: "
        + repr({key: plan.get("questions") for key, plan in plans.items()
                if not plan.get("approved")}))
    mapped, _ = build_starting_import(source, inspection, plans.values(),
                                      profile=profile, period=period)
    draft = imported_draft(profile, period, 'Synthetic Editor', mapped)
    return draft, mapped, inspection, plans


def _tree_snapshot(root):
    snapshot = {}
    for path in sorted(Path(root).rglob('*')):
        if path.is_file():
            snapshot[str(path.relative_to(root))] = (
                path.stat().st_size, hashlib.sha256(path.read_bytes()).hexdigest())
    return snapshot


def _expanded_over_budget_variant(source, directory):
    """Same report plus compressible padding parts: expanded bytes over the
    package budget while the compressed file stays small."""
    from app.monthly_report_import import MAX_EXPANDED_BYTES

    variant = directory / 'synthetic-media-heavy-over-expanded.docx'
    chunk = b'x' * (1024 * 1024)
    padding_parts = 3
    padding_each = MAX_EXPANDED_BYTES // padding_parts + 1024 * 1024
    with ZipFile(source) as original, ZipFile(variant, 'w', compression=8) as archive:
        for info in original.infolist():
            archive.writestr(info.filename, original.read(info.filename))
        for index in range(padding_parts):
            with archive.open(f'customXml/synthetic-padding-{index}.xml', 'w') as part:
                remaining = padding_each
                while remaining > 0:
                    piece = chunk if remaining >= len(chunk) else chunk[:remaining]
                    part.write(piece)
                    remaining -= len(piece)
    return variant


def _starting_import_stage(directory, checkpoint, samples, *, monthly_photos=12,
                           photo_size=(4800, 3200)):
    """#462: media-heavy Starting import under the capped profile.

    Success arm builds an editable draft from a media-heavy starting
    report; two refusal arms prove atomic refusal (original and prior
    draft byte-identical, no partial writes): the selected-images
    preparation budget (cap lowered in-process only, never raised — the
    production value is recorded) and the real expanded-package budget.
    """
    from app import monthly_report_sections as sections
    from app.monthly_report_import import (
        ImportError as _ImportRefusal, MAX_EXPANDED_BYTES, MAX_NORMALIZED_BYTES)

    def arm_peak(mark):
        window = [used for _, used in samples[mark:]]
        return max(window, default=0)

    receipt = {'production_preparation_budget_bytes': MAX_NORMALIZED_BYTES,
               'production_expanded_budget_bytes': MAX_EXPANDED_BYTES}
    source, profile = _starting_import_fixture(
        directory, monthly_photos=monthly_photos, photo_size=photo_size)
    receipt['source_bytes'] = source.stat().st_size
    original_sha = hashlib.sha256(source.read_bytes()).hexdigest()

    checkpoint('starting-import-success-start')
    mark = len(samples)
    tick = monotonic()
    draft, mapped, inspection, plans = _run_starting_import(source, profile)
    blocks = {block.key: block for block in draft.blocks}
    assert blocks['contact_matrix'].extra_tables, "Standing contact table must populate"
    for slot in ('org_chart', 'business_hours_workflow', 'after_hours_workflow'):
        assert blocks[slot].asset_hashes, f"Standing {slot} picture must populate"
    assert all('CANARY-462-ACT' not in block.text for block in draft.blocks), (
        "Monthly activity text must not carry over")
    assert not any(block.key in ('activity_summary', 'improvements') and block.asset_hashes
                   for block in draft.blocks), "Monthly progress photos must not carry over"
    prepared_total = sum(len(data) for _, data in mapped.assets)
    assert 0 < prepared_total <= MAX_NORMALIZED_BYTES
    receipt['success'] = {
        'seconds': round(monotonic() - tick, 3),
        'sampled_peak_bytes': arm_peak(mark),
        'python_peak_rss_bytes': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024,
        'prepared_image_bytes': prepared_total,
        'prepared_images': len(mapped.assets),
        'draft_blocks': sorted(blocks),
        'draft_fingerprint': draft.fingerprint,
    }
    checkpoint('starting-import-success-ready')

    draft_state = (draft.fingerprint,
                   tuple((block.key, block.asset_hashes, block.text) for block in draft.blocks))
    runtime_root = Path(os.environ['EPC_DATA_DIR'])
    runtime_before = _tree_snapshot(runtime_root)

    def assert_atomic(label):
        assert hashlib.sha256(source.read_bytes()).hexdigest() == original_sha, (
            f"{label}: original starting report changed")
        assert (draft.fingerprint,
                tuple((block.key, block.asset_hashes, block.text)
                      for block in draft.blocks)) == draft_state, (
            f"{label}: prior draft changed after refusal")
        assert _tree_snapshot(runtime_root) == runtime_before, (
            f"{label}: refusal left partial writes in the runtime tree")

    # Refusal arm A: selected-images preparation budget. The cap is
    # lowered in-process to just under this fixture's prepared total
    # (never raised); the refusal code path and atomicity are the
    # production mechanism, exercised at journey scale.
    checkpoint('starting-import-refusal-budget-start')
    mark = len(samples)
    tick = monotonic()
    lowered = prepared_total - 1
    assert 0 < lowered < MAX_NORMALIZED_BYTES
    sections.MAX_NORMALIZED_BYTES = lowered
    try:
        try:
            _run_starting_import(source, profile)
        except ValueError as refusal:
            assert 'preparation budget' in str(refusal), str(refusal)
            refusal_text = str(refusal)
        else:
            raise AssertionError("Over-budget starting import was not refused")
    finally:
        sections.MAX_NORMALIZED_BYTES = MAX_NORMALIZED_BYTES
    assert_atomic('preparation-budget refusal')
    receipt['refusal_preparation_budget'] = {
        'seconds': round(monotonic() - tick, 3),
        'sampled_peak_bytes': arm_peak(mark),
        'python_peak_rss_bytes': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024,
        'lowered_cap_bytes': lowered,
        'observed_prepared_bytes': prepared_total,
        'refusal': refusal_text,
        'atomic': True,
    }
    checkpoint('starting-import-refusal-budget-ready')

    # Refusal arm B: real expanded-package budget, no cap lowered.
    checkpoint('starting-import-refusal-expanded-start')
    mark = len(samples)
    tick = monotonic()
    variant = _expanded_over_budget_variant(source, directory)
    variant_sha = hashlib.sha256(variant.read_bytes()).hexdigest()
    try:
        _run_starting_import(variant, profile)
    except _ImportRefusal as refusal:
        assert 'Expanded DOCX exceeds' in str(refusal), str(refusal)
        refusal_text = str(refusal)
    else:
        raise AssertionError("Over-expanded starting import was not refused")
    assert hashlib.sha256(variant.read_bytes()).hexdigest() == variant_sha
    assert_atomic('expanded-budget refusal')
    receipt['refusal_expanded_budget'] = {
        'seconds': round(monotonic() - tick, 3),
        'sampled_peak_bytes': arm_peak(mark),
        'python_peak_rss_bytes': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024,
        'variant_bytes': variant.stat().st_size,
        'refusal': refusal_text,
        'atomic': True,
    }
    checkpoint('starting-import-refusal-expanded-ready')
    return receipt


def main():
    from app import pdf_converter
    from app.monthly_report_docx import generate_report
    from app.monthly_report_preview import preview_section
    from app.monthly_report_preview_store import PreviewStore

    logging.basicConfig(level=logging.ERROR)
    # This probe has only synthetic inputs. Keep the real converter in the
    # acceptance path and expose the exception hidden by the DOCX fallback.
    original_converter = pdf_converter._BACKENDS['libreoffice']
    def observed_converter(path, **kwargs):
        try:
            return original_converter(path, **kwargs)
        except Exception:
            logging.exception('Synthetic resource probe converter failure')
            raise
    pdf_converter._BACKENDS['libreoffice'] = observed_converter
    events_before = _memory_events()
    limit, _ = _memory()
    if os.environ.get('RESOURCE_REQUIRE_512_MB') == '1' and (limit is None or limit > 512 * 1024 * 1024):
        raise RuntimeError('This acceptance probe must run inside the 512 MB container limit.')
    started, done, samples = monotonic(), Event(), []
    def sample():
        while not done.wait(.1):
            _, used = _memory()
            if used is not None:
                samples.append((monotonic(), used))
    sampler = Thread(target=sample, daemon=True)
    sampler.start()
    result = {'limit_bytes': limit, 'stages': [], 'phase': 'fixture'}
    def checkpoint(phase):
        result['phase'] = phase
        _, used = _memory()
        result['stages'].append({'name': phase, 'cgroup_bytes': used, 'python_rss_bytes': _current_rss()})
    store = PreviewStore()
    try:
        with tempfile.TemporaryDirectory(prefix='synthetic-report-resource-') as directory:
            directory = Path(directory)
            os.environ['EPC_DATA_DIR'] = str(directory / 'runtime')
            checkpoint('fixture-start')
            draft, assets, size = _fixture(directory)
            checkpoint('fixture-ready')
            result['source_bytes'] = size
            # Measure the actual current preflight heuristic, not raw source size.
            from app.monthly_report_docx import estimate_bytes
            from app.monthly_report_size_forecast import forecast_output_sizes
            predicted_input = estimate_bytes(draft, assets.__getitem__)
            forecast = forecast_output_sizes(predicted_input, libreoffice_available=True)
            result['preflight_heuristic_bytes'] = predicted_input
            result['word_forecast'] = [forecast.word.low, forecast.word.high]
            result['pdf_forecast'] = [forecast.pdf.low, forecast.pdf.high]
            for owner in ('synthetic-visitor-one', 'synthetic-visitor-two'):
                checkpoint(owner + '-start')
                tick = monotonic()
                preview = preview_section(draft, 'activity', assets.__getitem__)
                ticket = store.put(owner, preview)
                del preview
                visible = store.pages(owner, ticket, (0, 1), dpi=120)
                assert visible and len(visible) == 2
                assert all(raw.startswith(b'\xff\xd8') for _, raw in visible)
                result['stages'].append({'name': owner, 'seconds': round(monotonic()-tick, 3), 'pages': ticket.pages})
                del visible
                gc.collect()
            checkpoint('foreground-export-start')
            tick = monotonic()
            package = generate_report(draft, acknowledged_fingerprint=draft.fingerprint, asset_loader=assets.__getitem__)
            if not package.pdf:
                raise RuntimeError(package.pdf_error)
            # Prove the *unchanged native DOCX* still contains all ten
            # separate proposal tables while the PDF-only compactor operates.
            from docx import Document
            output_tables = Document(BytesIO(package.docx)).tables
            assert len(output_tables) == 10, f"Expected ten physical tables, got {len(output_tables)}"
            assert [len(table.columns) for table in output_tables] == [3 if i % 2 == 0 else 4 for i in range(10)]
            assert all("SYNTHETIC PREVIOUS REPORT ROW" not in cell.text
                       for table in output_tables for row in table.rows for cell in row.cells)
            assert all("$77,777.77" not in cell.text
                       for table in output_tables for row in table.rows for cell in row.cells)
            with ZipFile(BytesIO(package.docx)) as archive:
                all_native_xml = "\n".join(
                    archive.read(name).decode("utf8", "ignore")
                    for name in archive.namelist()
                    if name.endswith((".xml", ".rels", ".vml"))
                ).casefold()
                assert "synthetic previous report row" not in all_native_xml
                assert "$77,777.77" not in all_native_xml
            result['native_word_tables'] = len(output_tables)
            with pymupdf.open(stream=package.pdf, filetype='pdf') as pdf:
                pdf_text = "\n".join(page.get_text() for page in pdf)
                assert 'Synthetic current inspection completed.' in pdf_text
                assert sum(len(page.get_images()) for page in pdf) >= 8
                for index in range(10):
                    marker = (f"Q-TEST-{731 + index}" if index % 2 == 0
                              else f"QA-V{index + 1:02d}")
                    assert marker in pdf_text, (
                        f"Native table {index + 1} marker {marker} was lost in PDF conversion")
                assert "SYNTHETIC PREVIOUS REPORT ROW" not in pdf_text
                assert "$77,777.77" not in pdf_text
                result['final_native_pdf_rows'] = 10
                result['final_pages'] = len(pdf)
            result['final_docx_bytes'] = len(package.docx)
            result['final_pdf_bytes'] = len(package.pdf)
            result['word_forecast_inside'] = forecast.word.low <= len(package.docx) <= forecast.word.high
            result['pdf_forecast_inside'] = forecast.pdf.low <= len(package.pdf) <= forecast.pdf.high
            assert result['word_forecast_inside'] and result['pdf_forecast_inside'], 'Native size forecast did not bracket the actual output'
            # Only the explicitly invented, source-row-sanitized fixture is
            # retained as CI evidence. Copy the output from the stopped Docker
            # container after memory-capped execution; never publish client files.
            evidence = Path('/tmp/monthly-synthetic-native-evidence')
            evidence.mkdir(parents=True, exist_ok=True)
            (evidence / 'SYNTHETIC-native-master.docx').write_bytes(package.docx)
            (evidence / 'SYNTHETIC-native-master.pdf').write_bytes(package.pdf)
            (evidence / 'manifest.json').write_text(json.dumps({
                'synthetic_only': True, 'distinct_native_word_tables': 10,
                'distinct_native_pdf_markers': result['final_native_pdf_rows'],
                'pdf_pages': result['final_pages'],
                'word_sha256': hashlib.sha256(package.docx).hexdigest(),
                'pdf_sha256': hashlib.sha256(package.pdf).hexdigest(),
                'source_report_bytes': size,
            }, indent=2) + '\n')
            result['stages'].append({'name': 'foreground-export', 'seconds': round(monotonic()-tick, 3)})
            result['starting_import'] = _starting_import_stage(directory, checkpoint, samples)
            result['cache'] = store.stats()
            assert result['cache']['pdf_bytes'] <= store.disk_limit
            assert result['cache']['raster_bytes'] <= store.raster_limit
    except Exception as exc:
        result['failure'] = str(exc)
        raise
    finally:
        checkpoint(result['phase'] + '-finished')
        result['memory_events_delta'] = {key: value - events_before.get(key, 0) for key, value in _memory_events().items()}
        store.close()
        done.set(); sampler.join(2)
        result['seconds'] = round(monotonic()-started, 3)
        result['sampled_peak_bytes'] = max((used for _, used in samples), default=0)
        result['python_peak_rss_bytes'] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024
        result['max_sampler_gap_seconds'] = round(max((b[0]-a[0] for a, b in zip(samples, samples[1:])), default=0), 3)
        print(json.dumps(result, indent=2), flush=True)
    assert result['memory_events_delta'].get('oom', 0) == 0
    assert result['memory_events_delta'].get('oom_kill', 0) == 0


if __name__ == '__main__':
    main()
