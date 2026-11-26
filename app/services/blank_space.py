"""Allocate adjacent blank page space with bounded exact text measurements."""

import math
from copy import deepcopy
from time import perf_counter
from types import SimpleNamespace

import numpy as np
import pymupdf as fitz

from app.services.layout_tools import layout_markup, minimum_body_size
from app.services.text_fitter import text_direction


def subtract(rect, occupied):
    """Split a rectangle into disjoint leftovers; never treat an L as a box."""
    rect, occupied = fitz.Rect(rect), fitz.Rect(occupied)
    cut = rect & occupied
    if cut.is_empty:
        return [rect]
    return [
        piece
        for piece in (
            fitz.Rect(rect.x0, rect.y0, rect.x1, cut.y0),
            fitz.Rect(rect.x0, cut.y1, rect.x1, rect.y1),
            fitz.Rect(rect.x0, cut.y0, cut.x0, cut.y1),
            fitz.Rect(cut.x1, cut.y0, rect.x1, cut.y1),
        )
        if not piece.is_empty and piece.get_area() > 0.01
    ]


class BlankPool:
    """Disjoint blank rectangles, split whenever some space is reserved."""

    def __init__(
        self, bounds, occupied, max_regions=1024, max_partitions=20000, cancel=None
    ):
        self.sequence = 0
        self.limit_reached = False
        partitions = 0
        free = [fitz.Rect(bounds)]
        for obstacle in occupied:
            if cancel:
                cancel.check()
            partitions += len(free)
            if partitions > max_partitions:
                self.limit_reached = True
                free = []
                break
            free = [piece for rect in free for piece in subtract(rect, obstacle)]
            if len(free) > max_regions:
                # Discarding smaller fragments loses opportunities, never safety.
                free = sorted(free, key=lambda r: -r.get_area())[:max_regions]
        self.free = [self.region(rect) for rect in free]

    def region(self, rect):
        self.sequence += 1
        return {"id": f"X_BLANK_RECT_{self.sequence}", "bbox": list(rect)}

    def available(self, candidate, owned):
        for extra in subtract(candidate, owned):
            covered = sum(
                (extra & fitz.Rect(region["bbox"])).get_area() for region in self.free
            )
            if covered < extra.get_area() - 0.02:
                return False
        return True

    def reserve(self, rect):
        borrowed, remaining = [], []
        for region in self.free:
            box = fitz.Rect(region["bbox"])
            cut = box & rect
            if cut.is_empty:
                remaining.append(region)
                continue
            borrowed.append({"blank_id": region["id"], "bbox": list(cut)})
            remaining.extend(self.region(piece) for piece in subtract(box, rect))
        self.free = remaining
        return borrowed


def footprint(block, layout=None):
    rect = fitz.Rect(block.bbox)
    for box in block.style.get("source_regions", []):
        rect |= fitz.Rect(box)
    if layout is not None:
        rect |= fitz.Rect(layout.bbox)
    return rect


def graphic_obstacles(source, blocks):
    """Keep images solid, but represent stroked cell borders as edges."""
    obstacles = []
    scans = [fitz.Rect(b.bbox) for b in blocks if b.style.get("ocr")]
    for image in source.get_image_info():
        rect = fitz.Rect(image["bbox"])
        if any(rect.contains(scan) or scan.contains(rect) for scan in scans):
            continue  # Scan canvas/text crops are checked against actual pixels.
        obstacles.append(rect)
    for drawing in source.get_drawings():
        pad = max(0.5, (drawing.get("width") or 0) / 2 + 0.25)
        if drawing["type"] != "s":
            obstacles.append(fitz.Rect(drawing["rect"]) + (-pad, -pad, pad, pad))
            continue
        for item in drawing["items"]:
            if item[0] == "re":
                r = fitz.Rect(item[1])
                edges = [
                    fitz.Rect(r.x0, r.y0, r.x1, r.y0),
                    fitz.Rect(r.x0, r.y1, r.x1, r.y1),
                    fitz.Rect(r.x0, r.y0, r.x0, r.y1),
                    fitz.Rect(r.x1, r.y0, r.x1, r.y1),
                ]
            elif item[0] == "l":
                a, b = item[1:3]
                edges = [
                    fitz.Rect(
                        min(a.x, b.x), min(a.y, b.y), max(a.x, b.x), max(a.y, b.y)
                    )
                ]
            else:
                edges = [fitz.Rect(drawing["rect"])]
            obstacles.extend(r + (-pad, -pad, pad, pad) for r in edges)
    return obstacles


def pixel_obstacles(source, known, max_runs=2048):
    """Conservatively detect unmodelled ink, including lettering inside scans."""
    scale = min(1.0, 1600 / max(source.rect.width, source.rect.height))
    pix = source.get_pixmap(
        matrix=fitz.Matrix(scale, scale), colorspace=fitz.csRGB, alpha=False
    )
    rgb = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3)
    paper = np.percentile(rgb[::4, ::4], 90, axis=(0, 1))
    if paper.mean() < 180:
        return None  # Dark/artwork-heavy pages need a different space policy.
    ink = np.max(np.abs(rgb.astype(float) - paper), axis=2) > 16
    for box in known:
        r = fitz.Rect(box) * fitz.Matrix(scale, scale)
        ink[
            max(0, math.floor(r.y0)) : min(pix.height, math.ceil(r.y1)),
            max(0, math.floor(r.x0)) : min(pix.width, math.ceil(r.x1)),
        ] = False
    # Four-pixel tiles include even thin marks; coalesce horizontal tile runs.
    tile = 4
    padded = np.pad(ink, ((0, (-pix.height) % tile), (0, (-pix.width) % tile)))
    grid = padded.reshape(
        padded.shape[0] // tile, tile, padded.shape[1] // tile, tile
    ).any(axis=(1, 3))
    result = []
    for row, values in enumerate(grid):
        changes = np.diff(np.r_[False, values, False].astype(int))
        for left, right in zip(
            np.flatnonzero(changes == 1), np.flatnonzero(changes == -1)
        ):
            result.append(
                fitz.Rect(
                    left * tile / scale,
                    row * tile / scale,
                    right * tile / scale,
                    (row + 1) * tile / scale,
                )
            )
            if len(result) > max_runs:
                return None
    return result


class BlankSpaceAllocator:
    def __init__(self, fonts, min_size=6, max_measurements=64):
        self.fonts, self.min_size = fonts, min_size
        self.max_measurements = max_measurements
        self.measurements = 0

    @staticmethod
    def eligible(entry):
        block, _, layout = entry
        return (
            layout.fit_status in {"fitted", "overflow"}
            and (
                layout.fit_status == "overflow"
                or layout.font_size < block.style["size"] - 0.25
            )
            and layout.font not in {"missing"}
            and block.type not in {"header", "footer", "footnote", "caption"}
            and not any(
                block.style.get(k)
                for k in (
                    "vertical",
                    "superscript",
                    "signature",
                    "unsupported_ocr",
                    "complex_table",
                )
            )
        )

    def domain(self, block, anchor, blocks, page):
        bounds = fitz.Rect(12, 12, page.width - 12, page.height - 12)
        cell = block.style.get("table_cell_bbox")
        if cell:
            bounds &= fitz.Rect(cell) + (0.75, 0.75, -0.75, -0.75)
        else:
            size = float(block.style["size"])
            for other in blocks:
                if other.id == block.id:
                    continue
                r = fitz.Rect(other.bbox)
                overlap_y = min(r.y1, anchor.y1) - max(r.y0, anchor.y0)
                if overlap_y > min(r.height, anchor.height) * 0.5:
                    # Leave a neutral gutter between independent side-by-side regions.
                    if r.x0 - anchor.x1 >= max(12, size):
                        bounds.x1 = min(bounds.x1, (r.x0 + anchor.x1) / 2 - 4)
                    if anchor.x0 - r.x1 >= max(12, size):
                        bounds.x0 = max(bounds.x0, (r.x1 + anchor.x0) / 2 + 4)
                gap = r.y0 - anchor.y1
                if gap > 0 and r.x0 < anchor.x1 and r.x1 > anchor.x0:
                    if other.type != block.type or gap > size * 2:
                        bounds.y1 = min(bounds.y1, r.y0 - max(6, min(18, gap / 2)))
                gap_above = anchor.y0 - r.y1
                if gap_above > 0 and r.x0 < anchor.x1 and r.x1 > anchor.x0:
                    if other.type != block.type or gap_above > size * 2:
                        bounds.y0 = max(
                            bounds.y0, r.y1 + max(6, min(18, gap_above / 2))
                        )
        return bounds

    @staticmethod
    def grow(rect, side, bounds, obstacles):
        result = fitz.Rect(rect)
        if side in {"left", "right"}:
            limit = bounds.x0 if side == "left" else bounds.x1
            for other in obstacles:
                if other.y0 >= rect.y1 or other.y1 <= rect.y0:
                    continue
                if side == "right" and other.x1 > rect.x1 + 0.01:
                    limit = min(limit, max(rect.x1, other.x0))
                if side == "left" and other.x0 < rect.x0 - 0.01:
                    limit = max(limit, min(rect.x0, other.x1))
            if side == "right":
                result.x1 = max(rect.x1, limit)
            else:
                result.x0 = min(rect.x0, limit)
        elif side == "up":
            limit = bounds.y0
            for other in obstacles:
                if (
                    other.x0 < rect.x1
                    and other.x1 > rect.x0
                    and other.y0 < rect.y0 - 0.01
                ):
                    limit = max(limit, min(rect.y0, other.y1))
            result.y0 = min(rect.y0, limit)
        else:
            limit = bounds.y1
            for other in obstacles:
                if (
                    other.x0 < rect.x1
                    and other.x1 > rect.x0
                    and other.y1 > rect.y1 + 0.01
                ):
                    limit = min(limit, max(rect.y1, other.y0))
            result.y1 = max(rect.y1, limit)
        return result

    def measure(self, block, translation, layout, box, size, page):
        if self.measurements >= self.max_measurements:
            return None
        self.measurements += 1
        candidate = SimpleNamespace(bbox=list(box), font=layout.font, font_size=size)
        try:
            content, css, archive = layout_markup(
                block, translation, candidate, self.fonts
            )
            with fitz.open() as doc:
                target = doc.new_page(width=page.width, height=page.height)
                spare, _ = target.insert_htmlbox(
                    box, content, css=css, archive=archive, scale_low=1
                )
                if spare < 0:
                    return None
                glyphs = [
                    fitz.Rect(s["bbox"])
                    for b in target.get_text("dict")["blocks"]
                    for line in b.get("lines", [])
                    for s in line["spans"]
                    if s["text"].strip()
                ]
            if not glyphs:
                return None
            ink = fitz.Rect(glyphs[0])
            for r in glyphs[1:]:
                ink |= r
            return min(box.height, box.height - spare + 0.1), ink
        except (ValueError, RuntimeError):
            return None

    def compact(self, entry, box, size, measured, page):
        block, translation, layout = entry
        height, ink = measured
        anchor = fitz.Rect(layout.bbox)
        height = max(anchor.height, height)
        y0 = max(box.y0, min(anchor.y0, anchor.y1 - height))
        used = fitz.Rect(box.x0, y0, box.x1, y0 + height)
        width = min(box.width, max(fitz.Rect(layout.bbox).width, ink.width + 2))
        align = block.style.get("align", "left")
        rtl = text_direction(translation.target_language, translation.script) == "rtl"
        if align == "center":
            middle = (box.x0 + box.x1) / 2
            used.x0, used.x1 = middle - width / 2, middle + width / 2
        elif align != "justify":
            if rtl or align == "right":
                used.x0 = used.x1 - width
            else:
                used.x1 = used.x0 + width
        # Retain the original area inside the wrapping box when borrowing above
        # or to the opposite side, rather than moving text to a distant patch.
        width = used.width
        x0 = max(box.x0, anchor.x1 - width, min(used.x0, anchor.x0))
        used.x0, used.x1 = x0, x0 + width
        # Re-measure the compact rectangle: wrapping is width-dependent.
        if self.measure(block, translation, layout, used, size, page) is not None:
            return used
        return box

    def apply(self, entries, blocks, page, source, cancel=None):
        started = perf_counter()
        self.measurements = 0
        report = {
            "changed_blocks": [],
            "allocations": [],
            "blank_rectangles": [],
            "remaining_rectangles": [],
            "measurement_budget": self.max_measurements,
        }
        candidates = [entry for entry in entries if self.eligible(entry)]
        if not candidates:
            return {**report, "measurements": 0, "elapsed_ms": 0}
        layouts = {b.id: layout for b, _, layout in entries}
        owned = {b.id: footprint(b, layouts.get(b.id)) + (-2, -2, 2, 2) for b in blocks}
        graphics = graphic_obstacles(source, blocks)
        known = [*owned.values(), *graphics]
        pixels = pixel_obstacles(source, known)
        if pixels is None:
            return {
                **report,
                "measurements": 0,
                "skipped": "complex_background",
                "elapsed_ms": (perf_counter() - started) * 1000,
            }
        obstacles = known + pixels
        pool = BlankPool(
            fitz.Rect(12, 12, page.width - 12, page.height - 12),
            obstacles,
            cancel=cancel,
        )
        if pool.limit_reached:
            return {
                **report,
                "measurements": 0,
                "skipped": "geometry_budget",
                "elapsed_ms": (perf_counter() - started) * 1000,
            }
        report["blank_rectangles"] = deepcopy(pool.free)
        reservations = []
        candidates.sort(
            key=lambda e: (
                e[2].fit_status != "overflow",
                e[2].font_size / max(0.01, e[0].style["size"]),
                e[0].reading_order,
            )
        )
        for entry in candidates:
            if cancel:
                cancel.check()
            if self.measurements >= self.max_measurements:
                break
            block, translation, layout = entry
            anchor = fitz.Rect(layout.bbox)
            bounds = self.domain(block, anchor, blocks, page)
            if bounds.is_empty or not bounds.contains(anchor):
                continue
            own = owned[block.id]
            barriers = [
                piece for r in obstacles + reservations for piece in subtract(r, own)
            ]
            side = (
                "left"
                if text_direction(translation.target_language, translation.script)
                == "rtl"
                else "right"
            )
            directions = [(side, "down"), ("down", side), ("down",), (side,)]
            opposite = "right" if side == "left" else "left"
            fallback = [
                (opposite, "down"),
                ("up", side),
                ("up", opposite),
                (opposite, "up", side),
            ]
            if block.style.get("align") == "center":
                directions += [("left", "right", "down"), ("down", "left", "right")]
            boxes = {}
            for rank, sequence in [(0, s) for s in directions] + [
                (1, s) for s in fallback
            ]:
                box = fitz.Rect(anchor)
                for direction in sequence:
                    box = self.grow(box, direction, bounds, barriers)
                if box.get_area() > anchor.get_area() + 0.1 and pool.available(
                    box, own
                ):
                    boxes.setdefault(tuple(box), (rank, box))
            ordered = [
                box
                for _, box in sorted(
                    boxes.values(), key=lambda item: (item[0], -item[1].get_area())
                )
            ]
            original = float(block.style["size"])
            best = None
            for box in ordered:
                if self.measurements >= self.max_measurements - 1:
                    break
                measured = self.measure(block, translation, layout, box, original, page)
                if measured is not None:
                    best = (box, original, measured)
                    break
            if best is None:
                ratio = minimum_body_size(block, translation, 1.0)
                floor = min(
                    original, max(self.min_size, 8 if block.style.get("ocr") else 0)
                ) / max(0.01, ratio)
                if layout.fit_status == "fitted":
                    floor = max(floor, layout.font_size + 0.25)
                for box in sorted(ordered, key=lambda r: -r.get_area())[:3]:
                    if self.measurements >= self.max_measurements - 1:
                        break
                    low, high = floor, original
                    if low > high:
                        continue
                    measured = self.measure(block, translation, layout, box, low, page)
                    if measured is None:
                        continue
                    found = (box, low, measured)
                    for _ in range(6):
                        if self.measurements >= self.max_measurements - 1:
                            break
                        middle = (low + high) / 2
                        measured = self.measure(
                            block, translation, layout, box, middle, page
                        )
                        if measured is None:
                            high = middle
                        else:
                            low = middle
                            found = (box, middle, measured)
                    if best is None or found[1] > best[1]:
                        best = found
            if best is None:
                continue
            box, size, measured = best
            if layout.fit_status == "fitted" and size < layout.font_size + 0.24:
                continue
            used = self.compact(entry, box, size, measured, page)
            before = {
                "bbox": list(layout.bbox),
                "font_size": layout.font_size,
                "fit_status": layout.fit_status,
            }
            borrowed = pool.reserve(used + (-2, -2, 2, 2))
            reservations.append(used + (-2, -2, 2, 2))
            layout.bbox, layout.font_size = list(used), size
            layout.fit_status, layout.line_breaks = (
                "fitted",
                translation.text.splitlines(),
            )
            report["changed_blocks"].append(block.id)
            report["allocations"].append(
                {
                    "block_id": block.id,
                    "before": before,
                    "available_bbox": list(box),
                    "reserved_bbox": list(used),
                    "font_size": size,
                    "original_font_size": original,
                    "borrowed": borrowed,
                }
            )
        report["remaining_rectangles"] = pool.free
        return {
            **report,
            "measurements": self.measurements,
            "elapsed_ms": (perf_counter() - started) * 1000,
        }
