"""Create an invented 85 MiB media-heavy DOCX without retaining its images in RAM."""

from io import BytesIO
from pathlib import Path
from random import Random
import struct
import zlib
from zipfile import ZIP_STORED, ZipFile

from docx import Document
from docx.shared import Inches
from PIL import Image


def write_source(path: Path) -> Path:
    """Write three distinct, referenced synthetic PNG images in a Word report."""
    path = Path(path)
    if path.exists():
        raise FileExistsError("Choose a new path for the synthetic report.")
    document = Document()
    document.add_heading("Synthetic Site A", 0)
    document.add_paragraph("October 2026 Monthly Report")
    document.add_heading("1 Organizational Chart", 1)
    labels = ("Organization chart", "Business-hours outage procedure", "After-hours outage procedure")
    for number, label in enumerate(labels):
        placeholder = BytesIO()
        Image.new("RGB", (2, 2), (number * 80, 24, 100)).save(placeholder, "PNG")
        placeholder.seek(0)
        paragraph = document.add_paragraph()
        paragraph.add_run(label + "\n")
        paragraph.add_run().add_picture(placeholder, width=Inches(3))
    document.add_heading("2 Monthly Activity Summary", 1)
    document.add_paragraph("Synthetic work remains editable.")
    template = BytesIO()
    document.save(template)
    template.seek(0)

    def png_chunk(stream, kind, data):
        stream.write(struct.pack(">I", len(data)) + kind + data
                     + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff))

    def write_image(stream, seed):
        width, height = 4096, 2400
        stream.write(b"\x89PNG\r\n\x1a\n")
        png_chunk(stream, b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        compressor = zlib.compressobj(1)
        noise = Random(seed)
        for _ in range(height):
            data = compressor.compress(b"\0" + noise.randbytes(width * 3))
            if data:
                png_chunk(stream, b"IDAT", data)
        png_chunk(stream, b"IDAT", compressor.flush())
        png_chunk(stream, b"IEND", b"")

    with ZipFile(template) as original, ZipFile(path, "x", compression=ZIP_STORED) as package:
        for member in original.infolist():
            if member.filename.startswith("word/media/image") and member.filename.endswith(".png"):
                number = int(Path(member.filename).stem.removeprefix("image"))
                with package.open(member.filename, "w") as image:
                    write_image(image, number)
            else:
                package.writestr(member.filename, original.read(member.filename))
    return path


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="A new destination for synthetic DOCX data")
    args = parser.parse_args()
    result = write_source(args.output)
    print(f"Synthetic report written: {result.stat().st_size:,} bytes")
