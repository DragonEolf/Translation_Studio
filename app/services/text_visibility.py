"""Distinguish visible PDF lettering from hidden searchable text over images."""

import pymupdf as fitz


def has_visible_text(page):
    return any(
        span["type"] != 3
        and span["opacity"] > 0
        and any(chr(char[0]).strip() for char in span["chars"])
        for span in page.get_texttrace()
    )


def image_backed_text(page):
    hidden = [
        span
        for span in page.get_texttrace()
        if (span["type"] == 3 or span["opacity"] == 0)
        and any(chr(char[0]).strip() for char in span["chars"])
    ]
    if not hidden:
        return False
    images = [fitz.Rect(image["bbox"]) for image in page.get_image_info()]
    for span in hidden:
        rect = fitz.Rect(span["bbox"])
        if any((rect & image).get_area() >= rect.get_area() * 0.5 for image in images):
            return True
    return not has_visible_text(page) and bool(page.get_drawings())
