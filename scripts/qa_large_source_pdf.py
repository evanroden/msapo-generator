"""Large photographic evidence-PDF fixture shared by the latency QA
journey and the preview heap-reclaim tests.

Kept free of browser imports so plain pytest environments (which do
not install Playwright) can build the fixture.
"""


def _large_source_pdf(label, pages=48):
    """Realistic-size evidence PDF: many pages, each with a photograph.

    Distinct page text keeps every page a separate evidence page; a small
    set of photo-like JPEGs cycles so generation stays fast while the file
    remains multi-megabyte like a real equipment-inspection bundle.

    The frames are deliberately photo-like (smooth gradient, equipment
    shapes, mild sensor noise), not pure random noise: a noise frame makes
    the app's local OCR burn the whole 90-second ingest budget on the first
    20 pages (several seconds per page) and hallucinate text from the noise,
    so the upload never reaches the source-review controls inside the
    journey's 90-second wait. A real photograph reads in well under a
    second; these frames do the same (~0.3 s per page at the mild noise
    level used here) while staying multi-megabyte.
    """
    import pymupdf
    from PIL import Image, ImageDraw
    import random as _random
    from io import BytesIO as _BytesIO

    frames = []
    for seed in range(8):
        rng = _random.Random(9100 + seed)
        frame = Image.new("RGB", (1600, 1200))
        draw = ImageDraw.Draw(frame)
        for y in range(1200):
            base = (120 + int(60 * y / 1200), 140 + int(40 * y / 1200),
                    150 + int(30 * y / 1200))
            draw.line([(0, y), (1600, y)], fill=base)
        draw.rectangle([200, 300, 700, 950], fill=(90, 100, 110),
                       outline=(40, 45, 55), width=6)
        draw.rectangle([750, 450, 1400, 900], fill=(150, 160, 165),
                       outline=(60, 65, 70), width=6)
        draw.rectangle([300, 150, 1300, 280], fill=(70, 80, 95),
                       outline=(30, 35, 45), width=4)
        for _ in range(24):
            x0 = rng.randint(100, 1400)
            y0 = rng.randint(100, 1000)
            draw.ellipse([x0, y0, x0 + rng.randint(40, 140),
                          y0 + rng.randint(40, 120)],
                         fill=(rng.randint(60, 200), rng.randint(60, 200),
                               rng.randint(60, 200)))
        noise = Image.frombytes(
            "L", (400, 300), rng.randbytes(400 * 300)).resize((1600, 1200))
        frame = Image.blend(frame, Image.merge("RGB", (noise, noise, noise)), 0.06)
        raw = _BytesIO()
        frame.save(raw, format="JPEG", quality=92)
        frames.append(raw.getvalue())
        frame.close()
    with pymupdf.open() as document:
        for number in range(1, pages + 1):
            page = document.new_page()
            page.insert_text((45, 65), "TEST ONLY - ALL RECORDS INVENTED")
            page.insert_text((45, 100), f"Synthetic {label} equipment inspection page {number}.")
            page.insert_text((45, 135), "September 2026; Demo North; follow-up remains open.")
            page.insert_image(pymupdf.Rect(45, 160, 545, 535),
                              stream=frames[(number - 1) % len(frames)])
        return document.tobytes()
