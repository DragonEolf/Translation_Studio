"""Validate OCR responses and map pixel coordinates to PDF document regions."""

import numpy as np
import pymupdf as fitz

from app.config import StudioError
from app.providers.ocr import validate_response
from app.services.ocr_overlaps import overlap_reviews


class OCRReaderAgent:
    @staticmethod
    def _glyph_height(png, box):
        """Estimate glyph height from ink pixels inside an OCR box."""
        pixmap = fitz.Pixmap(png)
        rgb = np.frombuffer(pixmap.samples, np.uint8).reshape(
            pixmap.height, pixmap.width, pixmap.n
        )[:, :, :3]
        x0, y0, x1, y1 = [int(round(value)) for value in box]
        crop = rgb[max(0, y0) : min(pixmap.height, y1), max(0, x0) : min(pixmap.width, x1)]
        if crop.size == 0:
            return None
        gray = crop.mean(axis=2)
        background = float(np.percentile(gray, 90))
        ink = gray < max(40.0, background - 28.0)
        # Anti-aliased letters often leave one- or two-pixel gaps between
        # their dark rows. Bridge those gaps so a glyph is measured as one
        # text band rather than as several tiny fragments.
        active = ink.sum(axis=1) >= max(1, int(crop.shape[1] * 0.002))
        active = np.convolve(active.astype(np.int8), np.ones(3, dtype=np.int8), mode="same") > 0
        changes = np.diff(np.r_[False, active, False].astype(np.int8))
        runs = [end - start for start, end in zip(
            np.flatnonzero(changes == 1), np.flatnonzero(changes == -1)
        )]
        return float(np.median(runs)) if runs else None

    def image(self, source, number, dpi):
        with fitz.open(source) as pdf:
            pixmap = pdf[number - 1].get_pixmap(dpi=dpi, alpha=False)
            return pixmap.tobytes("png"), pixmap.width, pixmap.height

    def blocks(
        self, document_id, number, metadata, response, pixel_width, pixel_height, png=None
    ):
        validate_response(response)
        results = []
        for index, raw in enumerate(response["blocks"]):
            if not raw["text"].strip():
                continue
            x0, y0, x1, y1 = raw["bbox_xyxy"]
            if x0 < 0 or y0 < 0 or x1 > pixel_width + 1 or y1 > pixel_height + 1:
                raise StudioError(
                    "invalid_ocr_response",
                    "OCR coordinates exceed page image boundaries",
                    502,
                )
            bbox = [
                x0 * metadata["width"] / pixel_width,
                y0 * metadata["height"] / pixel_height,
                min(x1, pixel_width) * metadata["width"] / pixel_width,
                min(y1, pixel_height) * metadata["height"] / pixel_height,
            ]
            label = raw.get("label", "Paragraph").lower()
            kind = (
                "heading"
                if "title" in label
                else "table"
                if label == "table"
                else "list_item"
                if label == "list"
                else "caption"
                if "caption" in label
                else label
                if label in {"header", "footer", "footnote"}
                else "paragraph"
            )
            glyph_height = self._glyph_height(png, (x0, y0, x1, y1)) if png else None
            size = round(
                min(24.0, glyph_height * metadata["height"] / pixel_height / 0.6)
                if glyph_height
                else 24.0,
                1,
            )
            results.append(
                {
                    "id": f"{document_id}-p{number}-ocr{index}",
                    "document_id": document_id,
                    "page_number": number,
                    "type": kind,
                    "reading_order": raw.get("order", index),
                    "bbox": bbox,
                    "source_text": raw["text"],
                    "style": {
                        "font": "OCR-estimated",
                        "size": size,
                        "color": 0,
                        "bold": kind == "heading",
                        "ocr": True,
                        "complex_table": kind == "table",
                        "unsupported_ocr": label
                        in {"equation", "expression", "chart", "diagram", "image"},
                    },
                    "confidence": raw.get("conf", 0),
                }
            )
            if raw.get("polygon_xy") is not None:
                results[-1]["style"]["source_polygon"] = [
                    [
                        min(x, pixel_width) * metadata["width"] / pixel_width,
                        min(y, pixel_height) * metadata["height"] / pixel_height,
                    ]
                    for x, y in raw["polygon_xy"]
                ]
        reviews = overlap_reviews(results)
        for block in results:
            if block["id"] in reviews:
                block["style"]["ocr_overlap_with"] = reviews[block["id"]]
        return results
