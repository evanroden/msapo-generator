"""Reviewed public logos on persistent storage, never fetched during a rerun.

A small PNG-only bundle installs explicit contract mappings in one atomic
manifest. Report snapshots keep their own pinned copies; refreshing this
catalog cannot silently change an existing report or custom logo.
"""

from dataclasses import asdict, dataclass, replace
from datetime import date
from io import BytesIO
import json
from urllib.parse import urlsplit
from zipfile import BadZipFile, ZipFile
import zlib

from PIL import Image, ImageOps, UnidentifiedImageError
import streamlit as st

from app.image_open import open_image
from app import monthly_report_library as library
from app.monthly_report_model import ResolvedBlock

MAX_BUNDLE_BYTES = 32 * 1024 * 1024
MAX_IMAGE_BYTES = 4 * 1024 * 1024


class LogoArtworkError(ValueError):
    """Missing or invalid artwork in an otherwise valid storage namespace."""


@dataclass(frozen=True)
class BrandLogo:
    key: str
    title: str
    contracts: tuple[str, ...]
    asset: str
    source_url: str
    asset_url: str
    checked_on: str
    source_note: str = ""


@dataclass(frozen=True)
class BrandingState:
    revision: int
    logos: tuple[BrandLogo, ...]
    actor: str
    updated_at: str
    action: str = "save"


def _path():
    return library._root() / "branding"


def _logos(values):
    if not isinstance(values, list) or not 1 <= len(values) <= 100:
        raise ValueError("A logo collection needs between 1 and 100 logos.")
    result, keys, contracts = [], set(), set()
    for value in values:
        try:
            logo = BrandLogo(**(value | {"contracts": tuple(value["contracts"])}))
            library._valid_key(logo.key)
            if (not isinstance(value["contracts"], list) or len(logo.contracts) > 100
                    or not logo.title.strip() or len(logo.title) > 200
                    or not isinstance(logo.source_note, str) or len(logo.source_note) > 1000
                    or logo.key in keys or not library._ASSET.fullmatch(logo.asset)
                    or not logo.asset.endswith(".png")):
                raise ValueError
            date.fromisoformat(logo.checked_on)
            for url in (logo.source_url, logo.asset_url):
                parsed = urlsplit(url)
                if len(url) > 2000 or parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
                    raise ValueError
            for contract in logo.contracts:
                library._contract_directory(contract)
                if contract in contracts:
                    raise ValueError
                contracts.add(contract)
            keys.add(logo.key)
            result.append(logo)
        except (TypeError, KeyError, AttributeError, ValueError) as exc:
            raise ValueError("Check logo names, source links, review dates and unique contract mappings.") from exc
    return tuple(result)


@st.cache_data(max_entries=32, show_spinner=False)
def _image(raw, reference):
    """Cache only a successful validation result, keyed by the exact bytes/ref.

    Decoding on every card rerun would undo the existing card-image cache.
    No image bytes or decoded buffers are returned into this validation cache.
    """
    if not raw or len(raw) > MAX_IMAGE_BYTES or library.asset_reference(raw, "png") != reference:
        raise LogoArtworkError("A logo is empty, too large or does not match its fingerprint.")
    try:
        with open_image(BytesIO(raw), formats=("PNG",)) as image:
            if image.format != "PNG" or not 1 <= image.width <= 2400 or not 1 <= image.height <= 1600:
                raise LogoArtworkError("Logos must be PNG images no larger than 2400 × 1600 pixels.")
            image.verify()
        # PNG.verify checks framing/checksums, not the compressed pixel stream.
        # Decode within the bounds checked above before these bytes can become
        # shared artwork. Reopen because verify invalidates the first image.
        with open_image(BytesIO(raw), formats=("PNG",)) as image:
            image.load()
    except LogoArtworkError:
        raise
    except (OSError, SyntaxError, ValueError, UnidentifiedImageError, Image.DecompressionBombError) as exc:
        raise LogoArtworkError("A logo image could not be read. Logos must be PNG images.") from exc


def inspect_bundle(raw):
    """Read bounded data only. No SVG, URL fetches or ZIP extraction to disk."""
    if not raw or len(raw) > MAX_BUNDLE_BYTES:
        raise ValueError("Choose a logo collection ZIP up to 32 MB.")
    try:
        with ZipFile(BytesIO(raw)) as archive:
            members = archive.infolist()
            names = [m.filename for m in members]
            if (len(names) > 101 or len(names) != len(set(names))
                    or sum(m.file_size for m in members) > MAX_BUNDLE_BYTES
                    or any(m.file_size > MAX_IMAGE_BYTES or m.flag_bits & 1 for m in members)
                    or "manifest.json" not in names):
                raise ValueError("Logo collection exceeds its safe reading limits.")
            if archive.getinfo("manifest.json").file_size > 300_000:
                raise ValueError("Logo descriptions are too large.")
            value = json.loads(archive.read("manifest.json"))
            if not isinstance(value, dict) or value.get("schema") != 1:
                raise ValueError("Unsupported logo collection format.")
            logos = _logos(value.get("logos"))
            expected = {"manifest.json", *("assets/" + logo.asset for logo in logos)}
            if set(names) != expected:
                raise ValueError("Only the listed PNG logos and manifest are allowed in this collection.")
            assets = {}
            for logo in logos:
                if logo.asset not in assets:
                    data = archive.read("assets/" + logo.asset)
                    _image(data, logo.asset)
                    assets[logo.asset] = data
            return logos, assets
    except (BadZipFile, zlib.error, UnicodeError, json.JSONDecodeError, KeyError, RuntimeError) as exc:
        raise ValueError("The logo collection is not a readable, complete ZIP.") from exc


def load_branding(revision=None):
    if revision is not None and (type(revision) is not int or revision < 1):
        raise ValueError("Invalid logo history revision.")
    path = _path() / (f"history/{revision:08d}.json" if revision else "manifest.json")
    if not path.exists() and revision is None:
        return None
    value = library._read(path)
    return BrandingState(value["revision"], _logos(value["logos"]), value["actor"], value["updated_at"], value.get("action", "save"))


def save_branding(logos, assets, *, expected_revision, actor, confirmed, action="save"):
    actor = library._confirmation(actor, confirmed)
    logos = _logos(json.loads(library._json([asdict(v) for v in logos])))
    path = _path()
    with library._locked(path):
        current = load_branding()
        if expected_revision != (current.revision if current else 0):
            raise library.RevisionConflict("The shared logos changed. Reload and review the current collection before saving.")
        for logo in logos:
            raw = assets.get(logo.asset)
            if raw is None:
                # Restoring a saved collection must use the same bounded,
                # integrity-checked read as normal report/logo reuse.
                # Never allocate an unrestricted saved asset before _image.
                raw = read_logo(logo)
            _image(raw, logo.asset)
            library._atomic_write(path / "assets" / logo.asset, raw)
        state = BrandingState(expected_revision + 1, logos, actor, library._now(), action)
        encoded = library._store_json_bytes({"schema": 1, **asdict(state)})
        library._atomic_write(path / "history" / f"{state.revision:08d}.json", encoded)
        library._atomic_write(path / "manifest.json", encoded)
        return state


def restore_branding(revision, *, expected_revision, actor, confirmed):
    old = load_branding(revision)
    return save_branding(old.logos, {}, expected_revision=expected_revision, actor=actor,
                         confirmed=confirmed, action=f"restore:{revision}")


def find_logo(contract=None, *, brand=False, state=None):
    state = state or load_branding()
    if not state:
        return None
    return next((v for v in state.logos if (v.key == "enfra" if brand else contract in v.contracts)), None)


def read_logo(logo):
    if not library._ASSET.fullmatch(logo.asset):
        raise LogoArtworkError("Invalid saved logo reference.")
    # Resolve/revalidate the namespace outside artwork error handling. A reset
    # or lease failure must stop the operation, not turn into a missing logo.
    path = _path() / "assets" / logo.asset
    library._qa_path_guard(path)
    try:
        if path.stat().st_size > MAX_IMAGE_BYTES:
            raise LogoArtworkError("A saved logo exceeds the image size limit.")
        # A saved image can grow or be replaced between stat() and open().
        # Bound the allocation at the read itself, without modifying the
        # retained artwork or silently accepting a truncated image.
        with path.open("rb") as stream:
            raw = stream.read(MAX_IMAGE_BYTES + 1)
        if len(raw) > MAX_IMAGE_BYTES:
            raise LogoArtworkError("A saved logo exceeds the image size limit.")
    except OSError as exc:
        library._qa_path_guard(path)
        raise LogoArtworkError("A saved logo image could not be read.") from exc
    library._qa_path_guard(path)
    _image(raw, logo.asset)
    library._qa_path_guard(path)
    return raw


@st.cache_data(max_entries=32, show_spinner=False)
def card_image(raw):
    """Bounded memoization of the *UI-only* logo canvas.

    Contract selectors redraw on every checkbox change. Re-encoding dozens of
    already verified branding assets on every rerun slows the click response,
    particularly under Render's 0.5 CPU limit. The cache is content-keyed and
    stores only small 480x192 UI images, never report originals or permissions.
    """
    # Uniform screen canvas only; printed logos retain their own proportions.
    with open_image(BytesIO(raw), formats=("PNG",)) as image:
        image = image.convert("RGBA")
        corners = [image.getpixel(point) for point in ((0, 0), (image.width-1, 0), (0, image.height-1), (image.width-1, image.height-1))]
        background = corners[0] if len(set(corners)) == 1 and corners[0][3] == 255 else (255, 255, 255, 255)
        fitted = ImageOps.contain(image, (448, 160), Image.Resampling.LANCZOS)
        canvas = Image.new("RGBA", (480, 192), background)
        canvas.alpha_composite(fitted, ((480-fitted.width)//2, (192-fitted.height)//2))
        output = BytesIO()
        canvas.convert("RGB").save(output, "PNG")
        return output.getvalue()


def apply_defaults(draft, assets, *, skip_slots=()):
    """Fill empty logos except source slots explicitly preserved by the caller."""
    blocks = {block.key: block for block in draft.blocks}
    state = load_branding()
    if not state:
        return draft
    for key in ("client_logo", "brand_logo"):
        if key in skip_slots:
            continue
        block = blocks.get(key)
        if block and (block.asset_hashes or block.source == "Omit"):
            continue
        logo = find_logo(draft.profile.contract, brand=key == "brand_logo", state=state)
        if logo:
            assets[logo.asset] = read_logo(logo)
            block = ResolvedBlock(key, "Library", asset_hashes=(logo.asset,))
            # The shared collection was explicitly reviewed when saved, and
            # read_logo verified these exact bytes. Reusing it is not a new
            # client-page review; a later custom replacement changes this stamp.
            from app.monthly_report_asset_review import approve_all_assets
            blocks[key] = approve_all_assets(block)
    return replace(draft, blocks=tuple(blocks.values()))


def refresh_proven_prior_default_brand(block, trusted_source_refs, assets):
    """Upgrade only an exact former shared default proved by this source.

    User-selected/replaced, omitted, annotated, or otherwise changed blocks are
    never upgraded. The caller must supply source-specific, current catalog
    identity evidence; this helper changes only the new draft, not history.
    """
    from app.monthly_report_asset_review import approve_all_assets
    from app.monthly_report_model import ResolvedBlock
    if block is None or block.key != 'brand_logo' or block.source != 'Library' or len(block.asset_hashes) != 1:
        return block
    expected = approve_all_assets(ResolvedBlock('brand_logo', 'Library', asset_hashes=block.asset_hashes))
    if block != expected:
        return block
    current = load_branding()
    latest = find_logo(brand=True, state=current) if current else None
    if latest is None or latest.asset not in trusted_source_refs or latest.asset == block.asset_hashes[0]:
        return block
    # Bound history reads. Missing/damaged historical artwork cannot authorize
    # an update; storage/lease errors still propagate rather than being hidden.
    for revision in range(current.revision - 1, max(0, current.revision - 33), -1):
        try:
            prior = load_branding(revision)
        except library.LibraryError as exc:
            if isinstance(exc.__cause__, FileNotFoundError):
                return block  # Missing history cannot prove a prior default.
            raise  # Never hide corrupt storage or a namespace/lease failure.
        old = find_logo(brand=True, state=prior) if prior else None
        if old is None or old.asset != block.asset_hashes[0]:
            continue
        try:
            read_logo(old)
            raw = read_logo(latest)
        except LogoArtworkError:
            return block
        if load_branding() != current:
            raise ValueError('Shared branding changed while importing. Review the cover again.')
        assets[latest.asset] = raw
        return approve_all_assets(ResolvedBlock('brand_logo', 'Library', asset_hashes=(latest.asset,)))
    return block
