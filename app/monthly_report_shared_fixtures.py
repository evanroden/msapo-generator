"""Explicitly shared fixture storage for the hidden testing area.

This library deliberately has NO owner login or visitor authorization. Anyone
who can reach a route wired to it can list, upload, read, download and replay
its fixtures, including every original byte and all supplied metadata. Hiding
that route from navigation does not make its contents private or confidential.
Visitor contexts are ignored, so coworkers and agents see the same library.

The shared access policy and disk markers are separate from FixtureVault's
owner-only policy. No anonymous visitor is represented as an AuthorizedOwner.
Restrictive filesystem permissions protect against accidental local access;
they do not restrict visitors to a future shared application route.

Only the immutable native-DOCX storage engine is reused here. The explicit
existing root is never inferred from live report storage, environment settings
or the working directory. This module installs no UI, URL or importer, and
proves neither Render persistence nor run/reset isolation. There is no purge
operation; repeated uploads create distinct immutable fixture receipts.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
import os

from app import monthly_report_fixture_vault as storage


_FIXTURES = "_enfra_shared_fixtures_v1"
_RUNS = "_enfra_shared_fixture_runs_v1"
# Admission bound for one authentic fixture original, matching the raised
# DOCX intake cap (MAX_DOCX_BYTES in monthly_report_import). A fixture the
# production Starting-report importer would accept must be admittable here;
# the vault's expanded/member/XML budgets still guard the native reader.
MAX_FIXTURE_BYTES = 256 * 1024 * 1024
# Library and disposable-copy totals hold at least two maximum-size
# originals, so one large AUTH fixture never blocks the next scenario.
MAX_LIBRARY_BYTES = 512 * 1024 * 1024
MAX_RUN_COPY_BYTES = 512 * 1024 * 1024

# Names used by the streamed shared upload and its route guidance.
MAX_SHARED_FIXTURE_BYTES = MAX_FIXTURE_BYTES
MAX_SHARED_LIBRARY_BYTES = MAX_LIBRARY_BYTES
MAX_SHARED_RUN_COPY_BYTES = MAX_RUN_COPY_BYTES


@dataclass(frozen=True)
class SharedAudience:
    """A fixed public access policy, never an authenticated person's identity."""

    audience: str = "all-visitors"
    authentication: str = "none"


SHARED_AUDIENCE = SharedAudience()


def _marker(bucket: str) -> bytes:
    return storage._json_bytes({
        "schema": 1, "bucket": bucket,
        "audience": SHARED_AUDIENCE.audience,
        "authentication": SHARED_AUDIENCE.authentication,
    })


class _SharedStorage(storage.FixtureVault):
    """Reuse immutable operations with an intentionally different access policy.

    The inherited operations still check the policy before an operation and
    before returning bytes or committing a new entry. The fixed shared policy
    grants all visitors; these checks do not authenticate a request.
    """

    def _authorize(self, context, request, expected=None):
        if expected is not None and expected != SHARED_AUDIENCE:
            raise storage.VaultIntegrityError("Shared fixture access policy changed during the operation.")
        return SHARED_AUDIENCE

    @contextmanager
    def _owner_directory(self, audience, *, runs=False, create=False):
        # Override the owner's storage hook without adopting any owner bucket.
        # Descriptor traversal and marker validation are the original engine's
        # no-follow primitives, including all intermediate root components.
        self._authorize(None, None, audience)
        bucket = _RUNS if runs else _FIXTURES
        with storage._root(self._root) as root:
            with storage._marked_dir(root, bucket, _marker(bucket), create) as directory:
                yield directory, self._root / bucket

    def list(self, context=None) -> storage.VaultListing:
        request = storage.AccessRequest("list")
        audience = self._authorize(context, request)
        result = storage.VaultListing(())
        with storage._root(self._root) as root:
            if _FIXTURES in os.listdir(root):
                with storage._marked_dir(root, _FIXTURES, _marker(_FIXTURES), False) as directory:
                    with storage._admission_lock(directory):
                        result, _ = self._scan(directory)
        self._authorize(context, request, audience)
        return result

    @contextmanager
    def open_staged(self, context, fixture_id):
        # This path is deliberately available only on the no-login shared
        # shelf. The owner-only vault never exposes a file before its final
        # authorization check.
        request = storage.AccessRequest("stage", fixture_id)
        audience = self._authorize(context, request)
        with self._open_source(audience, fixture_id) as source:
            self._authorize(context, request, audience)
            yield source
        self._authorize(context, request, audience)

    def upload(self, context, original, metadata):
        # Validate before creating the resource-lock bucket so malformed
        # requests do not create storage. Existing byte callers stay bounded.
        storage._validate_metadata(metadata)
        if not isinstance(original, bytes) or not original or len(original) > self._max_fixture:
            raise storage.VaultQuotaExceeded("Fixture original exceeds the upload limit.")
        storage._check_native_package(original)
        from app.monthly_report_fixture_admission import guard_shared_fixture_write
        with guard_shared_fixture_write(self._root, len(original)):
            return super().upload(context, original, metadata)

    def upload_staged(self, context, original, metadata):
        source = storage.staged_file(original, self._max_fixture)
        storage._validate_metadata(metadata)
        from app.monthly_report_fixture_admission import guard_shared_fixture_write
        with guard_shared_fixture_write(self._root, source.size):
            return super().upload_staged(context, source, metadata)

    def upload_stream(self, context, upload, metadata):
        """Stage and publish a browser upload under the shared disk lock."""
        storage._validate_metadata(metadata)
        declared = getattr(upload, "size", None)
        if type(declared) is not int or declared < 1 or declared > self._max_fixture:
            raise storage.VaultQuotaExceeded("Fixture original exceeds the upload limit or has no valid size.")
        from app.monthly_report_fixture_admission import guard_shared_fixture_write
        from app.monthly_report_streamed_upload import stage_upload
        # The temporary source and immutable copy coexist until publication.
        # Use the declared size as a hard bound, including if it was understated.
        with guard_shared_fixture_write(self._root, 2 * declared) as directory:
            with stage_upload(upload, declared, staging_dir=directory) as staged:
                if staged.size != declared:
                    raise ValueError("The report upload changed size while it was staged.")
                return super().upload_staged(context, staged, metadata)

    def replay_copy(self, context, fixture_id, *, run_id, generation):
        storage._identifier(run_id)
        storage._identifier(generation)
        receipt = self.receipt(context, fixture_id)
        from app.monthly_report_fixture_admission import guard_shared_fixture_write
        with guard_shared_fixture_write(self._root, receipt.original_size):
            return super().replay_copy(context, fixture_id, run_id=run_id, generation=generation)


class SharedFixtureLibrary:
    """All visitors share one explicitly rooted, immutable fixture library.

    ``visitor_context`` is accepted only so callers can pass their ordinary
    request context without inventing a shared login. It is intentionally
    ignored and grants no identity, ownership, isolation or access restriction.
    Metadata confirmation records a supplied assertion, not a verified actor.
    """

    audience = SHARED_AUDIENCE

    def __init__(self, storage_root: Path, *,
                 max_fixture_bytes: int = MAX_FIXTURE_BYTES,
                 max_library_bytes: int = MAX_LIBRARY_BYTES,
                 max_run_copy_bytes: int = MAX_RUN_COPY_BYTES):
        self._storage = _SharedStorage(
            storage_root,
            max_fixture_bytes=max_fixture_bytes,
            max_owner_bytes=max_library_bytes,
            max_run_copy_bytes=max_run_copy_bytes,
        )

    def list(self, *, visitor_context=None) -> storage.VaultListing:
        return self._storage.list(visitor_context)

    def upload(self, original: bytes, metadata: storage.FixtureMetadata, *,
               visitor_context=None) -> storage.FixtureReceipt:
        return self._storage.upload(visitor_context, original, metadata)

    def upload_staged(self, original, metadata: storage.FixtureMetadata, *,
                      visitor_context=None) -> storage.FixtureReceipt:
        """Store a request-owned staged upload without allocating its full DOCX."""
        return self._storage.upload_staged(visitor_context, original, metadata)

    def upload_stream(self, original, metadata: storage.FixtureMetadata, *,
                      visitor_context=None) -> storage.FixtureReceipt:
        """Stage and store a browser upload while reserving its disk copies."""
        return self._storage.upload_stream(visitor_context, original, metadata)

    def read(self, fixture_id: str, *, visitor_context=None) -> storage.FixtureOriginal:
        return self._storage.read(visitor_context, fixture_id)

    def receipt(self, fixture_id: str, *, visitor_context=None) -> storage.FixtureReceipt:
        """Read a hash-verified receipt without materializing the original."""
        return self._storage.receipt(visitor_context, fixture_id)

    @contextmanager
    def open_staged(self, fixture_id: str, *, visitor_context=None):
        """Yield a bounded immutable source suitable for a private run copy."""
        with self._storage.open_staged(visitor_context, fixture_id) as source:
            yield source

    def download(self, fixture_id: str, *, visitor_context=None) -> bytes:
        """Return publicly shared bytes; this does not install a download URL."""
        return self._storage.download(visitor_context, fixture_id)

    def replay_copy(self, fixture_id: str, *, run_id: str, generation: str,
                    visitor_context=None) -> storage.ReplayCopy:
        """Create a separate byte copy, not an imported or reset-leased run."""
        return self._storage.replay_copy(visitor_context, fixture_id,
                                         run_id=run_id, generation=generation)
