"""Read and write verified native DOCX packages in bounded ZIP chunks.

The caller supplies the passive package produced by ``passive_docx_into``.
The package traversal, relationship handling, part factories and serialization
are the same ones used by python-docx; physical ZIP I/O is chunked.
"""
from io import BytesIO
import time
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from docx.opc.constants import CONTENT_TYPE as CT
from docx.opc.package import PartFactory, Unmarshaller
from docx.opc.packuri import CONTENT_TYPES_URI, PACKAGE_URI
from docx.opc.pkgreader import PackageReader, _ContentTypeMap
from docx.opc.pkgwriter import PackageWriter
from docx.package import Package


_READ_CHUNK = 1024 * 1024


class _ChunkedZipReader:
    """The physical reader interface expected by python-docx's package walker."""

    def __init__(self, source):
        self._archive = ZipFile(source, 'r')

    def close(self):
        self._archive.close()

    def blob_for(self, uri):
        with self._archive.open(uri.membername) as stream:
            output = BytesIO()
            while chunk := stream.read(_READ_CHUNK):
                output.write(chunk)
            return output.getvalue()

    @property
    def content_types_xml(self):
        return self.blob_for(CONTENT_TYPES_URI)

    def rels_xml_for(self, source_uri):
        try:
            return self.blob_for(source_uri.rels_uri)
        except KeyError:
            return None


def read_native_document(source):
    """Return python-docx's document model for an already verified ZIP stream."""
    physical = _ChunkedZipReader(source)
    try:
        content_types = _ContentTypeMap.from_xml(physical.content_types_xml)
        relationships = PackageReader._srels_for(physical, PACKAGE_URI)
        parts = PackageReader._load_serialized_parts(physical, relationships, content_types)
        reader = PackageReader(content_types, relationships, parts)
    finally:
        physical.close()
    package = Package()
    Unmarshaller.unmarshal(reader, package, PartFactory)
    document_part = package.main_document_part
    if document_part.content_type != CT.WML_DOCUMENT_MAIN:
        raise ValueError("file '%s' is not a Word file, content type is '%s'" %
                         (source, document_part.content_type))
    return document_part.document


class _ChunkedZipWriter:
    """The physical writer interface expected by python-docx's package writer."""

    def __init__(self, destination):
        self._archive = ZipFile(destination, 'w', compression=ZIP_DEFLATED)

    def close(self):
        self._archive.close()

    def write(self, uri, blob):
        # Match ZipFile.writestr's metadata and known-size ZIP64 decision;
        # slice a read-only view so large media never needs a second buffer.
        info = ZipInfo(uri.membername, date_time=time.localtime(time.time())[:6])
        info.compress_type = self._archive.compression
        info._compresslevel = self._archive.compresslevel
        info.external_attr = 0o600 << 16
        info.file_size = len(blob)
        with self._archive.open(info, 'w') as member:
            view = memoryview(blob)
            for offset in range(0, len(view), _READ_CHUNK):
                member.write(view[offset:offset + _READ_CHUNK])


def write_native_document(document, destination):
    """Serialize python-docx's normal package graph with bounded member writes."""
    package = document.part.package
    for part in package.parts:
        part.before_marshal()
    parts = package.parts
    physical = _ChunkedZipWriter(destination)
    try:
        PackageWriter._write_content_types_stream(physical, parts)
        PackageWriter._write_pkg_rels(physical, package.rels)
        PackageWriter._write_parts(physical, parts)
    finally:
        physical.close()
