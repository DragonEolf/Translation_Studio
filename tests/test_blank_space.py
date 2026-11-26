"""Exercise real fitting, shared space ownership, barriers and page rollback."""

from copy import deepcopy
from types import SimpleNamespace as N

import pymupdf as fitz
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_studio import wait

from app.agents.checker import CheckerAgent
from app.config import Settings
from app.main import create_app
from app.models import Block, LayoutResult
from app.services.blank_space import BlankPool, BlankSpaceAllocator
from app.services.layout_tools import fits
from app.services.text_fitter import FontRegistry


def entry(
    identity="a", box=(30, 35, 130, 55), text=None, size=14, status="overflow", **style
):
    block = N(
        id=identity,
        bbox=list(box),
        page_number=1,
        type="paragraph",
        reading_order=ord(identity[0]),
        source_text="Source text",
        confidence=1,
        style={
            "size": size,
            "color": 0,
            "fixed_box": True,
            "source_regions": [list(box)],
            **style,
        },
    )
    translation = N(
        text=text or "Translated words need room to stay readable. " * 3,
        target_language="en",
        script="native",
        metadata_json={},
    )
    layout = N(
        bbox=list(box),
        font="sans-serif",
        font_size=size if status == "overflow" else size / 2,
        fit_status=status,
        line_breaks=[],
    )
    return block, translation, layout


def source_page(document, entries, width=400, height=300):
    page = document.new_page(width=width, height=height)
    for block, _, _ in entries:
        page.insert_text(
            (block.bbox[0], block.bbox[1] + 14), "Source text", fontsize=12
        )
    return page


@pytest.mark.parametrize("status", ["overflow", "fitted"])
def test_full_blank_area_restores_original_size_and_releases_unused_space(status):
    item = entry(status=status)
    block, translation, layout = item
    old_source, old_text = deepcopy(block.bbox), translation.text
    with fitz.open() as pdf:
        page = source_page(pdf, [item])
        report = BlankSpaceAllocator(FontRegistry()).apply(
            [item], [block], N(width=400, height=300), page
        )
        assert report["changed_blocks"] == [block.id]
        assert layout.fit_status == "fitted" and layout.font_size == 14
        assert fits(
            block, translation, layout, FontRegistry(), N(width=400, height=300)
        )
        allocation = report["allocations"][0]
        assert (
            fitz.Rect(allocation["reserved_bbox"]).get_area()
            < fitz.Rect(allocation["available_bbox"]).get_area() / 2
        )
        assert allocation["borrowed"]
        assert report["remaining_rectangles"]
        reserved = fitz.Rect(layout.bbox) + (-2, -2, 2, 2)
        assert all(
            (reserved & fitz.Rect(r["bbox"])).get_area() < 0.01
            for r in report["remaining_rectangles"]
        )
    assert block.bbox == old_source and translation.text == old_text


def test_neighbors_cannot_spend_the_same_blank_area():
    items = [entry("a"), entry("b", (30, 140, 130, 160))]
    with fitz.open() as pdf:
        page = source_page(pdf, items)
        report = BlankSpaceAllocator(FontRegistry()).apply(
            items, [b for b, _, _ in items], N(width=400, height=300), page
        )
    assert report["changed_blocks"] == ["a", "b"]
    a, b = [fitz.Rect(layout.bbox) + (-2, -2, 2, 2) for _, _, layout in items]
    assert (a & b).get_area() < 0.01
    for first in report["allocations"][0]["borrowed"]:
        for second in report["allocations"][1]["borrowed"]:
            assert (
                fitz.Rect(first["bbox"]) & fitz.Rect(second["bbox"])
            ).get_area() < 0.01


def test_cell_borders_and_column_gutters_stay_protected():
    item = entry(box=(30, 35, 100, 55), table_cell_bbox=[20, 20, 180, 140])
    with fitz.open() as pdf:
        source = source_page(pdf, [item])
        source.draw_rect(fitz.Rect(20, 20, 180, 140))
        source.draw_rect(fitz.Rect(180, 20, 380, 140))
        report = BlankSpaceAllocator(FontRegistry()).apply(
            [item], [item[0]], N(width=400, height=300), source
        )
        assert report["changed_blocks"]
        assert fitz.Rect(20.75, 20.75, 179.25, 139.25).contains(fitz.Rect(item[2].bbox))
    left = entry(box=(30, 35, 150, 90))
    right = entry(
        "b", (240, 35, 370, 90), text="Unchanged right column", status="fitted"
    )
    right[2].font_size = 14
    with fitz.open() as pdf:
        page = source_page(pdf, [left, right])
        report = BlankSpaceAllocator(FontRegistry()).apply(
            [left, right], [left[0], right[0]], N(width=400, height=300), page
        )
        assert report["changed_blocks"] == ["a"]
        assert left[2].bbox[2] <= 191
        assert right[2].bbox == [240, 35, 370, 90]


def test_missing_translation_and_images_remain_obstacles():
    item = entry()
    retained = entry("b", (25, 85, 380, 120))[0]
    with fitz.open() as pdf:
        page = source_page(pdf, [item])
        pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 20, 20), False)
        pix.clear_with(100)
        page.insert_image(fitz.Rect(170, 25, 380, 280), pixmap=pix)
        BlankSpaceAllocator(FontRegistry()).apply(
            [item], [item[0], retained], N(width=400, height=300), page
        )
        box = fitz.Rect(item[2].bbox)
        assert (box & fitz.Rect(170, 25, 380, 280)).get_area() == 0
        assert (box & fitz.Rect(retained.bbox)).get_area() == 0
        assert box.y1 <= 83


def test_ocr_canvas_is_not_free_space_but_blank_paper_is():
    item = entry(ocr=True)
    with fitz.open() as raster:
        page = source_page(raster, [item])
        page.draw_rect(fitz.Rect(220, 80, 260, 120), fill=(0, 0, 0))
        png = page.get_pixmap().tobytes("png")
    with fitz.open() as pdf:
        page = pdf.new_page(width=400, height=300)
        page.insert_image(page.rect, stream=png)
        report = BlankSpaceAllocator(FontRegistry()).apply(
            [item], [item[0]], N(width=400, height=300), page
        )
        assert report["changed_blocks"] == ["a"]
        assert item[2].font_size == 14
        assert (fitz.Rect(item[2].bbox) & fitz.Rect(220, 80, 260, 120)).get_area() == 0


def test_rtl_growth_uses_left_blank_space_and_preserves_styled_runs():
    from pathlib import Path

    fonts = FontRegistry(Path("fonts"))
    item = entry(box=(270, 35, 370, 55), rich_text={"version": 1})
    block, translation, layout = item
    translation.target_language = "ur"
    runs = [
        {"text": "یہ ایک طویل مثال ہے " * 4, "style": {"size": 14, "bold": True}},
        {"text": "1", "style": {"size": 7, "superscript": True}},
    ]
    translation.text = "".join(r["text"] for r in runs)
    translation.metadata_json = {"rich_text": {"runs": runs}}
    layout.font = fonts.resolve("ur", "native")
    before = deepcopy(translation.metadata_json)
    with fitz.open() as pdf:
        page = source_page(pdf, [item])
        report = BlankSpaceAllocator(fonts).apply(
            [item], [block], N(width=400, height=300), page
        )
        assert report["changed_blocks"] == ["a"]
        assert layout.bbox[0] < 270 and layout.bbox[2] == 370
        assert layout.font_size == 14
        assert fits(block, translation, layout, fonts, N(width=400, height=300))
    assert translation.metadata_json == before


def test_full_page_and_measurement_budget_leave_failed_layout_unchanged():
    item = entry(text="Cannot fit this text. " * 1000)
    before = deepcopy(vars(item[2]))
    with fitz.open() as pdf:
        page = source_page(pdf, [item])
        report = BlankSpaceAllocator(FontRegistry(), max_measurements=2).apply(
            [item], [item[0]], N(width=400, height=300), page
        )
        assert report["measurements"] <= 2
        assert not report["allocations"]
    assert vars(item[2]) == before


def test_blank_pool_splits_disjoint_leftovers_after_partial_reservation():
    pool = BlankPool(fitz.Rect(0, 0, 100, 100), [])
    borrowed = pool.reserve(fitz.Rect(20, 20, 60, 60))
    assert len(borrowed) == 1
    assert sum(fitz.Rect(r["bbox"]).get_area() for r in pool.free) == 8400
    for i, first in enumerate(pool.free):
        for second in pool.free[i + 1 :]:
            assert (
                fitz.Rect(first["bbox"]) & fitz.Rect(second["bbox"])
            ).get_area() == 0


@pytest.mark.parametrize("free_side", ["left", "above"])
def test_space_on_opposite_side_can_restore_normal_font_without_relocation(free_side):
    item = entry(box=(270, 200, 370, 220), text="A longer translated line of text")
    with fitz.open() as pdf:
        page = source_page(pdf, [item])
        page.draw_rect(fitz.Rect(12, 222, 388, 288), fill=(0, 0, 0))
        page.draw_rect(fitz.Rect(372, 12, 388, 222), fill=(0, 0, 0))
        if free_side == "left":
            page.draw_line((12, 198), (388, 198))
        else:
            page.draw_rect(fitz.Rect(12, 12, 268, 222), fill=(0, 0, 0))
        report = BlankSpaceAllocator(FontRegistry()).apply(
            [item], [item[0]], N(width=400, height=300), page
        )
        assert report["changed_blocks"] == ["a"]
        assert item[2].font_size == 14
        assert fitz.Rect(item[2].bbox).contains(fitz.Rect(item[0].bbox))
        assert fits(item[0], item[1], item[2], FontRegistry(), N(width=400, height=300))
        if free_side == "left":
            assert item[2].bbox[0] < 270
        else:
            assert item[2].bbox[1] < 200


@pytest.mark.parametrize("reject", [False, True])
def test_pipeline_reports_allocation_and_rolls_back_failed_candidates(
    tmp_path, monkeypatch, reject
):
    class Expanded:
        calls = 0

        async def translate(self, text, *args):
            self.calls += 1
            return {
                "translation": "A readable translated passage needs additional space. "
                * 3
            }

    if reject:
        real_check = CheckerAgent.run

        def checker(self, source, destination, number, entries):
            issues = real_check(self, source, destination, number, entries)
            for block, _, layout in entries:
                if (
                    fitz.Rect(layout.bbox).get_area()
                    > fitz.Rect(block.bbox).get_area() * 1.1
                ):
                    issues.append(
                        {
                            "block_id": block.id,
                            "page_number": number,
                            "code": "collision",
                            "stage": "checker",
                            "severity": "error",
                            "message": "Injected candidate collision",
                        }
                    )
            return issues

        monkeypatch.setattr(CheckerAgent, "run", checker)
    provider = Expanded()
    app = create_app(Settings(_env_file=None, studio_data_dir=tmp_path), provider)
    with fitz.open() as pdf:
        pdf.new_page(width=400, height=300).insert_text((30, 50), "Hello", fontsize=12)
        source = pdf.tobytes()
    with TestClient(app) as client:
        upload = client.post("/v1/documents", files={"file": ("source.pdf", source)})
        identity = upload.json()["document_id"]
        wait(client, upload)
        job = wait(
            client,
            client.post(
                f"/v1/documents/{identity}/translations", json={"target_language": "en"}
            ),
        )
        assert job["status"] in {"completed", "completed_with_issues"}, job
        report = client.get(
            f"/v1/documents/{identity}/artifacts/layout-report.json"
        ).json()["pages"][0]["blank_space"]
        assert report["allocations"] and report["accepted"] is not reject
        with app.state.sessions() as session:
            block = session.scalar(select(Block).where(Block.document_id == identity))
            layout = session.get(LayoutResult, block.id)
            if reject:
                assert layout.bbox == block.bbox
                assert layout.font_size < 12
                assert not report["remaining_rectangles"]
            else:
                assert layout.font_size == 12
                assert (
                    fitz.Rect(layout.bbox).get_area() > fitz.Rect(block.bbox).get_area()
                )
        assert provider.calls == 1
        assert (tmp_path / identity / "source.pdf").read_bytes() == source
