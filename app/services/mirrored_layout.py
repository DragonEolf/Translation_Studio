"""Mirror page geometry while restoring text crops in their readable orientation."""

from copy import deepcopy
from types import SimpleNamespace

import pymupdf as fitz

from app.config import StudioError
from app.services.scan_background import ScanBackground
from app.services.text_visibility import image_backed_text


def mirror_box(box, width):
    x0, y0, x1, y1 = box
    return [width - x1, y0, width - x0, y1]


def validate_source_rotation(source):
    with fitz.open(source) as pdf:
        if any(page.rotation for page in pdf):
            raise StudioError(
                "mirror_rotation_unsupported",
                "Normalize PDF page rotation before using mirrored layout.",
                422,
            )


def validate_extraction(source, pages):
    by_number = {p.number: p for p in pages}
    with fitz.open(source) as pdf:
        for index, page in enumerate(pdf):
            if by_number[index + 1].metadata_json.get(
                "extraction_method"
            ) != "ocr" and image_backed_text(page):
                raise StudioError(
                    "ocr_reinspection_required",
                    "This PDF has image-backed lettering and a hidden text layer. "
                    "Upload it again so OCR can locate and replace the visible text.",
                    422,
                )


def mirror_style(style, width):
    """Reflect geometry recursively, leaving text, IDs and formatting untouched.

    Reflection is its own inverse, so accepted repair styles can be converted
    back into original source coordinates before saving them.
    """
    boxes = {"bbox", "source_bbox", "table_cell_bbox", "cell"}
    box_lists = {"source_regions", "owners"}

    def convert(value, key=None):
        if key in boxes and isinstance(value, (list, tuple)) and len(value) == 4:
            return mirror_box(value, width)
        if key in box_lists:
            return [mirror_box(box, width) for box in value]
        if key == "source_polygon":
            return [[width - x, y] for x, y in value]
        if isinstance(value, dict):
            return {k: convert(v, k) for k, v in value.items()}
        if isinstance(value, list):
            return [convert(v) for v in value]
        return deepcopy(value)

    return convert(style)


def render_block(block, page):
    """Use detached mirrored geometry; stored source coordinates never change."""
    if not page.metadata_json.get("mirror_layout"):
        return block
    fields = (
        "id",
        "document_id",
        "page_number",
        "type",
        "reading_order",
        "bbox",
        "source_text",
        "style",
        "confidence",
    )
    result = SimpleNamespace(**{key: deepcopy(getattr(block, key)) for key in fields})
    result.bbox = mirror_box(block.bbox, page.width)
    result.style = mirror_style(block.style, page.width)
    return result


def render_source(storage, document_id, pages, blocks, cancel=None):
    """Build a reflected reference PDF from the original, never a previous output.

    Graphics are reflected as a page. Digital images move without reversing
    their pixels. Selectable text and known OCR regions are
    lifted from the original and placed at reflected positions without reversing
    their glyphs. PDF clips preserve native text and vector quality.
    """
    source = storage.path(document_id, "source.pdf")
    validate_extraction(source, pages)
    if not any(p.metadata_json.get("mirror_layout") for p in pages):
        return source
    validate_source_rotation(source)
    destination = storage.path(document_id, "mirrored-source.pdf")
    by_number = {p.number: p for p in pages}
    with fitz.open(source) as original, fitz.open() as output:
        for index, src in enumerate(original):
            if cancel:
                cancel.check()
            metadata = by_number[index + 1]
            if not metadata.metadata_json.get("mirror_layout"):
                output.insert_pdf(original, from_page=index, to_page=index)
                continue
            regions = (
                [
                    fitz.Rect(span["bbox"]) & src.rect
                    for item in src.get_text("dict")["blocks"]
                    for line in item.get("lines", [])
                    for span in line["spans"]
                    if span["text"].strip()
                ]
                if metadata.metadata_json.get("extraction_method") != "ocr"
                else []
            )
            ocr = [
                b for b in blocks if b.page_number == index + 1 and b.style.get("ocr")
            ]
            regions.extend(fitz.Rect(b.bbox) & src.rect for b in ocr)
            with fitz.open() as background:
                background.insert_pdf(original, from_page=index, to_page=index)
                base = background[0]
                if ocr:
                    paper = ScanBackground(src, [b.bbox for b in ocr])
                    for block in ocr:
                        paper.paint(base, block)
                # Remove native text only; images and structural paths survive.
                for rect in regions:
                    base.add_redact_annot(rect, fill=False)
                if regions:
                    base.apply_redactions(images=0, graphics=0, text=0)
                target = output.new_page(width=src.rect.width, height=src.rect.height)
                if base.get_contents():
                    target.show_pdf_page(target.rect, background, 0)
                    # Transform this invocation, not the shared source Form:
                    # later image crops reuse that Form without reflection.
                    for xref in target.get_contents():
                        output.update_stream(
                            xref,
                            f"q -1 0 0 1 {src.rect.width} 0 cm\n".encode()
                            + output.xref_stream(xref)
                            + b"\nQ",
                        )
                if not ocr and metadata.metadata_json.get("extraction_method") != "ocr":
                    # A photograph or logo is a readable unit. Move its rectangle
                    # but retain its own orientation, using the text-free source
                    # so overlaid native text is restored only once below.
                    for image in src.get_image_info():
                        rect = fitz.Rect(image["bbox"]) & src.rect
                        if not rect.is_empty:
                            target.show_pdf_page(
                                fitz.Rect(mirror_box(rect, src.rect.width)),
                                background,
                                0,
                                clip=rect,
                            )
                for rect in regions:
                    if cancel:
                        cancel.check()
                    if not rect.is_empty:
                        target.show_pdf_page(
                            fitz.Rect(mirror_box(rect, src.rect.width)),
                            original,
                            index,
                            clip=rect,
                        )
        temporary = destination.with_suffix(".tmp.pdf")
        output.save(temporary)
    temporary.replace(destination)
    return destination
