"""One reference report's organization artwork serves its contract from then on (#1637).

Distinct synthetic pictures are uploaded once at one hospital, reviewed and
saved. From then on every site's next report starts with them (owner, 29
December 2026). Saved reports keep the versions they were made with.
"""
from dataclasses import asdict, replace
from datetime import date
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from docx import Document
from docx.shared import Inches
from PIL import Image
from streamlit.testing.v1 import AppTest

from app import contracts
from app import monthly_report_designs as designs
from app import monthly_report_guided as guided
from app import monthly_report_library as library
from app import monthly_report_org_chart_defaults as charts
from app import monthly_report_section_preview_ui as section_preview
from app import monthly_report_section_ui as section_ui
from app import monthly_report_workflow_auto_policy as auto_policy
from app import monthly_report_workflow_standards as standards
from app.monthly_report_asset_review import approve_asset, pending_asset_indexes
from app.monthly_report_guided import complete_guided_sections
from app.monthly_report_import import imported_draft, inspect_docx
from app.monthly_report_model import Facility, ReportDraft, ReportPeriod, ReportProfile, ResolvedBlock
from app.monthly_report_reference_visuals import remember_reference
from app.monthly_report_setup import design_profile, start_report_month
from app.monthly_report_start_import import (
    analyze_starting_report, automatic_section_plans, automatic_workflow_selection, build_starting_import,
)
from tests.conftest import requires_libreoffice
from tests.test_monthly_organization_picture_pages import LATER_SECTIONS, organization_pages
from tests.test_monthly_organization_picture_titles import (
    CHART, COLOURS, CONTACTS, DAY, NIGHT, PAGES, TITLES, picture, shown, titled,
)
from tests.test_monthly_report_ui import ROOT

ACTOR = "Synthetic Editor"
CONTRACT, OTHER_CONTRACT = "Synthetic Contract Alpha", "Synthetic Contract Beta"
SEPTEMBER, OCTOBER, NOVEMBER = (ReportPeriod(2026, month) for month in (9, 10, 11))


def site(key, title, contract=CONTRACT):
    return ReportProfile(contract, key, title, (Facility(key, title),))


NORTH, SOUTH = site("north", "Synthetic North Hospital"), site("south", "Synthetic South Hospital")
ANNEX = site("annex", "Synthetic South Annex")
SAME_NAME = site("north", "Synthetic North Hospital", OTHER_CONTRACT)
TEMPLATE, CONTRACT_DESIGN = "Use ENFRA template", "Use a contract report"
COVER = "cover_photo"
NOTHING = dict.fromkeys((COVER, *PAGES), ())


def plain(colour):
    output = BytesIO()
    Image.new("RGB", (1280, 720), colour).save(output, "PNG")
    return output.getvalue()


def reference_report(path, profile, month, pages, cover=False):
    document = Document()
    document.add_heading(profile.title, 0)
    document.add_paragraph("Monthly Report " + month)
    if cover:
        document.add_paragraph("Cover photograph").add_run().add_picture(BytesIO(plain("teal")), width=Inches(6))
    document.add_heading("1 Organizational Chart", 1)
    titled(pages, "above")(document)
    document.add_heading("2 Monthly Activity Summary", 1)
    document.add_paragraph("Synthetic activity.")
    for title in LATER_SECTIONS:
        document.add_heading(title, 1)
        document.add_paragraph("Synthetic layout line for this section.")
    document.save(path)
    return path


def upload(path, profile, period):
    """What "Continue to this month's updates" saves from a reviewed starting report."""
    inspection = inspect_docx(path)
    analysis = analyze_starting_report(inspection, profile, period, ())
    plans = automatic_section_plans(inspection, analysis, source_path=path, profile=profile, period=period)
    assert analysis.site_relation == "same" and all(plan["approved"] for plan in plans.values())
    mapped, mappings = build_starting_import(path, inspection, plans.values(), profile=profile, period=period)
    profile = replace(design_profile(profile, inspection, mappings, mapped.overrides), excluded_sections=())
    draft, assets = imported_draft(profile, period, ACTOR, mapped), dict(mapped.assets)
    slots, source_period = automatic_workflow_selection(
        path, inspection, tuple(plans.values()), profile, period, None, verify=True)
    published = standards.persist_reference_workflows(
        draft, assets, source_sha=inspection.sha256, source_period=source_period, automatic_slots=slots)
    return SimpleNamespace(inspection=inspection, analysis=analysis, plans=plans, profile=profile,
                           draft=draft, assets=assets, published=published)


def approved(draft, keys):
    return replace(draft, blocks=tuple(
        approve_asset(block, 0) if block.key in keys and block.asset_hashes else block for block in draft.blocks))


def artwork(draft):
    """{page: picture references} for the cover photo and the organization section."""
    blocks = {block.key: block for block in draft.blocks}
    return {page: blocks[page].asset_hashes if page in blocks else () for page in (COVER, *PAGES)}


def shared(contract=CONTRACT):
    """{page: picture references} that every report of the contract starts with."""
    pages = {item.key: item.block.asset_hashes for item in standards.load_standards(contract).workflows}
    return pages | {page: item.block.asset_hashes for page in (CHART, CONTACTS)
                    for item in charts.load_defaults(contract, page).charts}


def waiting(draft):
    return {block.key for block in draft.blocks if block.key in (COVER, *PAGES) and pending_asset_indexes(block)}


@pytest.fixture
def opened(monkeypatch):
    """opened(site, month): the draft its page shows, starting the site's report first when it has none.

    design is one of the page's starting choices, or a Word report to upload.
    opened.app is that page, and opened.asks what it still asks the person to do.
    """
    monkeypatch.setattr(contracts, "contract_names", lambda: [CONTRACT, OTHER_CONTRACT])
    monkeypatch.setattr(section_preview, "render_section_preview", lambda *args, **kwargs: None)
    uploader, uploads = section_ui.st.file_uploader, []

    def file_uploader(label, *args, **kwargs):
        if label != "Starting report" or not uploads:
            return uploader(label, *args, **kwargs)
        upload = BytesIO(uploads[0].read_bytes())
        upload.name, upload.size = uploads[0].name, len(upload.getvalue())
        return upload
    monkeypatch.setattr(section_ui.st, "file_uploader", file_uploader)

    def opened(profile, period, design=TEMPLATE):
        monkeypatch.setattr(guided, "operator_today", lambda zone: date(period.year, period.month + 1, 7))
        app = AppTest.from_file(ROOT / "run_web.py", default_timeout=30).run()

        def press(label):
            for button in [button for button in app.button if button.label == label][:1]:
                button.click().run()

        def tick(title, ticked):
            for box in [box for box in app.checkbox if box.label == title and box.value != ticked]:
                (box.check() if ticked else box.uncheck()).run()

        def draft():
            try:
                return session_entry(app, "_draft", ReportDraft)[1]
            except StopIteration:
                return None

        app.segmented_control[0].set_value("Monthly report").run()
        press(profile.contract)
        if any(box.label == profile.title for box in app.checkbox):
            tick(profile.title, True)
        else:
            next(field for field in app.text_input if field.label == "Site name").set_value(profile.title).run()
        if draft() is None:
            if isinstance(design, Path):
                uploads.append(design)
                app.run()
                tick(NORTH.title, profile.title == NORTH.title)  # The page ticks the uploaded report's own site.
            else:
                press(design)
            next(field for field in app.text_input if field.label == "Your name").set_value(ACTOR).run()
            press("Continue to this month\N{RIGHT SINGLE QUOTATION MARK}s updates" if uploads else "Start this report")
            uploads.clear()
        assert not app.exception
        opened.app, opened.asks = app, [error.value for error in app.error]
        found = draft()
        assert found.period == period
        assert (found.profile.contract, [facility.title for facility in found.profile.facilities]) == (
            profile.contract, [profile.title])
        return found
    return opened


def saved_upload(path, profile, period):
    """An upload whose review is kept with the site, as the page does it."""
    got = upload(path, profile, period)
    review = {"sha256": got.inspection.sha256, "period": period.key, "actor": ACTOR,
              "inferred_source": asdict(got.analysis), "items": [asdict(item) for item in got.inspection.items],
              "section_plans": [dict(plan, tables={key: asdict(table) for key, table in plan["tables"].items()})
                                for plan in got.plans.values()]}
    library.save_report_setup(got.profile, got.draft, path, review, assets=tuple(got.assets.items()),
                              expected_revision=0, actor=ACTOR, confirmed=True, source_draft=got.draft)
    remember_reference(got.draft, source_sha=got.inspection.sha256)
    return got


def saved_reference(tmp_path, monkeypatch, pages, cover=False):
    """North's September report: uploaded, reviewed and saved."""
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "data"))
    path = reference_report(tmp_path / "north.docx", NORTH, "September 2026", pages, cover)
    before = path.read_bytes()
    got = saved_upload(path, NORTH, SEPTEMBER)
    draft = complete_guided_sections(got.draft)
    draft = replace(draft, profile=designs.pin(draft.profile, latest_master=True))
    unreviewed = waiting(draft)
    draft = approved(draft, (COVER, *PAGES))
    library.save_snapshot(draft, expected_revision=0, assets=tuple(got.assets.items()))
    on_upload = shared()
    guided._retain_approved_pictures(draft, got.assets, None)
    assert path.read_bytes() == before
    return SimpleNamespace(path=path, draft=draft, assets=got.assets, profile=got.profile, unreviewed=unreviewed,
                           on_upload=on_upload)


@pytest.fixture
def north(tmp_path, monkeypatch):
    return saved_reference(tmp_path, monkeypatch, (DAY, NIGHT, CONTACTS))


@pytest.fixture
def full(tmp_path, monkeypatch):
    """The same report with a cover photo and an organization chart as well."""
    saved = saved_reference(tmp_path, monkeypatch, PAGES, cover=True)
    assert all(artwork(saved.draft).values()) and not waiting(saved.draft)
    return saved


def test_one_review_places_each_picture_and_shares_it_with_the_contract(north):
    pictures = artwork(north.draft)
    assert {page: [shown(north.assets[ref]) for ref in refs] for page, refs in pictures.items() if refs} == {
        DAY: [DAY], NIGHT: [NIGHT], CONTACTS: [CONTACTS]}
    assert north.unreviewed == {DAY, NIGHT, CONTACTS}  # Each needed a person's decision.
    assert not waiting(north.draft)
    # Nothing is shared by the upload alone, and automatic updates stay off.
    assert not auto_policy.load(CONTRACT).enabled
    assert north.on_upload == {}
    assert shared() == {page: pictures[page] for page in (DAY, NIGHT, CONTACTS)}


def test_another_site_and_month_start_with_the_reviewed_pages(north, opened):
    south = opened(SOUTH, OCTOBER)
    assert artwork(south) == artwork(north.draft)
    assert not waiting(south)  # The same reviewed version needs no second upload or review.


@pytest.mark.parametrize("design", [TEMPLATE, CONTRACT_DESIGN, "north.docx"])
def test_another_site_starts_with_every_page_and_reviews_only_the_cover(full, opened, design):
    south = opened(SOUTH, OCTOBER, full.path if design == full.path.name else design)
    assert artwork(south) == artwork(full.draft)
    assert waiting(south) == {COVER}  # Offered without another upload, never taken as checked.
    assert [text for text in opened.asks if "Review the new or changed pictures in Cover photo" in text]


def test_a_report_started_but_never_saved_has_them_in_the_month_it_is_first_used(full, opened):
    started, later = opened(SOUTH, SEPTEMBER), opened(SOUTH, OCTOBER)
    assert started.profile.key == later.profile.key
    assert artwork(later) == artwork(started) == artwork(full.draft)
    assert waiting(later) == {COVER}


def own_report(tmp_path, monkeypatch, month, pages, colour="navy"):
    """South's own Word report, with pictures of its own on these pages."""
    for page in pages:
        monkeypatch.setitem(COLOURS, page, colour)
    return reference_report(tmp_path / "south.docx", SOUTH, month, pages)


def test_a_sites_own_report_keeps_its_pictures_and_takes_the_contracts_for_the_rest(
        full, opened, tmp_path, monkeypatch):
    shared_before = shared()
    own = opened(SOUTH, OCTOBER, own_report(tmp_path, monkeypatch, "October 2026", (DAY,)))
    assert own.profile.imported_from
    pictures = artwork(own)
    assert pictures == {**artwork(full.draft), COVER: (), DAY: pictures[DAY]}
    assert pictures[DAY] and pictures[DAY] != shared_before[DAY]
    assert waiting(own) == {DAY}  # Its own picture still needs a person's decision.
    assert shared() == shared_before  # An upload alone changes nothing for the others.


def test_pages_left_blank_in_a_saved_report_stay_blank_next_month(full, opened):
    south = opened(SOUTH, SEPTEMBER)
    library.save_snapshot(replace(south, blocks=tuple(
        ResolvedBlock(block.key, "This month") if block.key in NOTHING else block for block in south.blocks)),
        expected_revision=0)
    assert artwork(opened(SOUTH, OCTOBER)) == NOTHING


def test_a_chart_saved_for_the_contract_comes_before_the_uploaded_one(full, opened):
    changed, ref, raw = replaced(full.draft, CHART)
    block = next(block for block in changed.blocks if block.key == CHART)
    charts.save_default(changed, block, {ref: raw}, scope="contract", expected_revision=1,
                        expected_fingerprint=block.fingerprint, confirmed=True)
    south = opened(SOUTH, OCTOBER)
    assert artwork(south) == {**artwork(full.draft), CHART: (ref,)}
    assert waiting(south) == {COVER}
    assert library.load_snapshot(CONTRACT, "north", SEPTEMBER).draft == full.draft


def test_another_contract_gets_nothing_even_for_a_site_of_the_same_name(full, opened):
    assert shared(OTHER_CONTRACT) == {}
    assert artwork(opened(SAME_NAME, OCTOBER)) == NOTHING


def test_the_same_site_keeps_its_own_pages_next_month(north):
    following = start_report_month(library.load_snapshot(CONTRACT, "north", SEPTEMBER).draft, OCTOBER, profile=north.profile)
    assert artwork(following) == artwork(north.draft)
    assert not waiting(following)


def replaced(draft, page, colour="purple"):
    """(draft, reference, picture) after a new picture is chosen and reviewed in one report."""
    raw = plain(colour)
    ref = sha256(raw).hexdigest() + ".png"
    draft = replace(draft, blocks=tuple(
        ResolvedBlock(page, "This month", asset_hashes=(ref,)) if block.key == page else block for block in draft.blocks))
    return approved(draft, (page,)), ref, raw


def test_a_saved_replacement_serves_future_reports_only(north, opened):
    september = library.load_snapshot(CONTRACT, "north", SEPTEMBER).draft
    south = opened(SOUTH, OCTOBER)
    library.save_snapshot(south, expected_revision=0, assets=tuple(north.assets.items()))
    following, ref, raw = replaced(start_report_month(september, OCTOBER, profile=north.profile), DAY)
    before = standards.load_standards(CONTRACT)
    block = next(block for block in following.blocks if block.key == DAY)
    after = standards.save_standard(following, block, {ref: raw}, expected_revision=before.revision,
                                    expected_fingerprint=block.fingerprint, confirmed=True)
    assert after.revision == before.revision + 1
    pictures = artwork(north.draft)
    assert artwork(opened(ANNEX, NOVEMBER)) == {**pictures, DAY: (ref,)}
    # Saved reports keep the version they were made with. A site's next month takes the current one.
    assert library.load_snapshot(CONTRACT, "north", SEPTEMBER).draft == september
    assert artwork(library.load_snapshot(CONTRACT, south.profile.key, OCTOBER).draft)[DAY] == pictures[DAY]
    november = opened(SOUTH, NOVEMBER)
    assert artwork(november) == {**pictures, DAY: (ref,)} and not waiting(november)
    assert shared(OTHER_CONTRACT) == {}


@pytest.mark.parametrize("month,replaces", [("August", False), ("September", False), ("October", True)])
def test_an_uploaded_report_counts_for_its_own_month(full, tmp_path, monkeypatch, month, replaces):
    """South brings an older or a newer Word report into October. The contract has September's pages."""
    before = shared()
    got = saved_upload(own_report(tmp_path, monkeypatch, month + " 2026", PAGES), SOUTH, OCTOBER)
    # Last month's report needs no picture check (owner decision, 1 Jan 2027).
    assert waiting(got.draft) == (set() if month == "September" else set(PAGES))
    guided._retain_approved_pictures(got.draft, got.assets, None)
    assert shared() == before  # Waiting pictures, and last month's, change nothing shared.
    south = approved(got.draft, PAGES)
    guided._retain_approved_pictures(south, got.assets, None)
    own = {page: refs for page, refs in artwork(south).items() if page != COVER}
    assert set(own) == set(before) and not set(own.values()) & set(before.values())
    assert shared() == (own if replaces else before)
    assert artwork(south) == {COVER: (), **own}  # South's report keeps its own pages in any case.


def session_entry(app, suffix, kind):
    """(key, value) the open report keeps for this browser."""
    return next((key, value) for key, value in app.session_state.filtered_state.items()
                if key.startswith("report_guided_") and key.endswith(suffix) and isinstance(value, kind))


def press(app, label):
    next(button for button in app.button if button.label == label).click().run()
    assert not app.exception


def test_the_save_button_shares_only_what_that_save_approved(full, opened):
    south, app = opened(SOUTH, OCTOBER), opened.app
    contract = shared()

    def save(draft):
        app.session_state[session_entry(app, "_draft", ReportDraft)[0]] = draft
        app.run()
        press(app, "Save shared version")
        saves.append(library.load_snapshot(CONTRACT, south.profile.key, OCTOBER))
        assert [saved.revision for saved in saves] == list(range(1, len(saves) + 1))
        return saves[-1].draft
    saves = []

    south = save(approved(south, (COVER,)))
    assert shared() == contract  # Copies of the contract's pages are no new decision.
    changed, ref, raw = replaced(south, DAY)
    session_entry(app, "_assets", dict)[1][ref] = raw
    south = save(changed)
    assert artwork(south)[DAY] == (ref,) and shared() == {**contract, DAY: (ref,)}
    # North approves another one for the same month. South then saves a change somewhere else.
    october = start_report_month(full.draft, OCTOBER, profile=full.profile)
    newer, newer_ref, newer_raw = replaced(october, DAY, "maroon")
    guided._retain_approved_pictures(newer, {**full.assets, newer_ref: newer_raw}, october)
    assert shared() == {**contract, DAY: (newer_ref,)}
    south = save(replace(south, address_line="Synthetic Street 1"))
    assert artwork(south)[DAY] == (ref,)
    assert shared() == {**contract, DAY: (newer_ref,)}


def test_one_press_takes_the_contracts_contact_page(full, opened, tmp_path, monkeypatch):
    south, app = opened(SOUTH, OCTOBER, own_report(tmp_path, monkeypatch, "October 2026", (DAY, CONTACTS))), opened.app
    own, contract = artwork(south), shared()
    assert own[CONTACTS] not in ((), contract[CONTACTS])
    press(app, "Edit contacts")
    press(app, "Use saved contact page in this report")
    after = session_entry(app, "_draft", ReportDraft)[1]
    assert artwork(after) == {**own, CONTACTS: contract[CONTACTS]}
    assert waiting(after) == {DAY}  # The contract's page was reviewed already.


def pixels(raw):
    image = Image.open(BytesIO(raw)).convert("RGB")
    return image.size, image.tobytes()


@requires_libreoffice
@pytest.mark.parametrize("design", ["built-in", "company"])
def test_the_saved_report_prints_the_same_three_pages_after_reopening(north, tmp_path, design):
    if design == "company":
        from tests.test_monthly_report_designs import master_reference
        designs.install_master(master_reference(tmp_path), actor=ACTOR, expected_revision=0)
        template = designs.pin(north.draft.profile, latest_master=True).template
    else:
        template = "enfra_builtin:standard"
    ready = {"activity_summary": "Synthetic activity is complete.", "training_summary": "Synthetic training was held.",
             "equipment_issues": "Synthetic bearing review is complete."}
    draft = replace(north.draft, profile=replace(north.draft.profile, template=template), blocks=(
        *(block for block in north.draft.blocks if block.key not in ready),
        *(ResolvedBlock(key, "This month", text=text) for key, text in ready.items())))
    library.save_snapshot(draft, expected_revision=1, assets=tuple(north.assets.items()))
    saved = library.load_snapshot(CONTRACT, "north", SEPTEMBER).draft
    pages, used, _ = organization_pages(saved, lambda ref: library.read_asset(CONTRACT, "north", ref))
    assert [page.pictures for page in pages] == [(DAY,), (NIGHT,), (CONTACTS,)]
    assert [page.landscape for page in pages] == [True, True, False]
    for page, name in zip(pages, (DAY, NIGHT, CONTACTS)):
        assert [line for line in page.text if line in TITLES.values()] == [TITLES[name]]
    assert used == {DAY: [1], NIGHT: [1], CONTACTS: [1]}
    for name in (DAY, NIGHT, CONTACTS):  # Every pixel is the uploaded one.
        assert pixels(library.read_asset(CONTRACT, "north", artwork(saved)[name][0])) == pixels(picture(name))
