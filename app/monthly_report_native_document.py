"""Load a verified native DOCX without unbounded ZIP-member reads.

The caller supplies the passive package produced by ``passive_docx_into``.
The package traversal, relationship handling and part factories are the same
ones used by python-docx; only physical ZIP reads are chunked.
"""
from io import BytesIO
from zipfile import ZipFile

from docx.opc.constants import CONTENT_TYPE as CT
from docx.opc.package import PartFactory, Unmarshaller
from docx.opc.packuri import CONTENT_TYPES_URI, PACKAGE_URI
from docx.opc.pkgreader import PackageReader, _ContentTypeMap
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
