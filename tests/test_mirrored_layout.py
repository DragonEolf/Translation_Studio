"""Mirrored layouts preserve readable text, original geometry and repair bounds."""

from pathlib import Path
from types import SimpleNamespace as N

import numpy as np
import pymupdf as fitz
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_ocr import FakeOCR, image_backed_pdf, mixed_pdf
from test_studio import wait

from app.config import Settings
from app.main import create_app
from app.models import Block, LayoutResult, Page, Translation
from app.providers.repair import RepairSuggestion
from app.services.mirrored_layout import mirror_box, mirror_style, render_source
from app.services.storage import Storage


def source_pdf():
    with fitz.open() as pdf:
        page = pdf.new_page(width=400, height=300)
        page.insert_text((25, 50), "Hello", fontsize=14)
        page.insert_text((270, 100), "World", fontsize=14)
        page.draw_rect(fitz.Rect(20, 140, 150, 200), color=(0.9, 0.1, 0.2))
        pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 20, 20), False)
        pix.clear_with(100)
        pix.set_rect(fitz.IRect(0, 0, 10, 20), (240, 30, 30))
        page.insert_image(fitz.Rect(30, 220, 80, 270), pixmap=pix)
        return pdf.tobytes()


class Provider:
    def __init__(self):
        self.calls = 0

    async def translate(self, text, *args):
        self.calls += 1
        return {"translation": text.replace("Hello", "سلام").replace("World", "دنیا")}


def ready(client):
    upload = client.post("/v1/documents", files={"file": ("input.pdf", source_pdf())})
    identity = upload.json()["document_id"]
    assert wait(client, upload)["status"] == "completed"
    job = wait(
        client,
        client.post(
            f"/v1/documents/{identity}/translations", json={"target_language": "ur"}
        ),
    )
    assert job["status"] in {"completed", "completed_with_issues"}, job
    return identity


def test_mirrored_reference_moves_graphics_and_preserves_readable_source(tmp_path):
    storage = Storage(tmp_path)
    original = source_pdf()
    storage.path("doc", "source.pdf").write_bytes(original)
    page = N(number=1, width=400, metadata_json={"mirror_layout": True})
    path = render_source(storage, "doc", [page], [])
    with fitz.open(path) as pdf, fitz.open(stream=original, filetype="pdf") as src:
        expected = {w[4]: mirror_box(w[:4], 400) for w in src[0].get_text("words")}
        words = pdf[0].get_text("words")
        assert sorted(w[4] for w in words) == ["Hello", "World"]
        for word in words:
            assert list(word[:4]) == pytest.approx(expected[word[4]], abs=0.01)
        assert list(pdf[0].get_drawings()[0]["rect"]) == pytest.approx(
            [250, 140, 380, 200]
        )
        assert list(pdf[0].get_image_info()[0]["bbox"]) == pytest.approx(
            [320, 220, 370, 270]
        )
        pixels = pdf[0].get_pixmap(alpha=False)
        assert pixels.pixel(325, 240)[0] > 200
        assert pixels.pixel(365, 240)[0] < 150
    assert storage.path("doc", "source.pdf").read_bytes() == original


def test_automatic_mirrored_rerenders_and_review_keep_source_geometry(tmp_path):
    provider = Provider()
    app = create_app(
        Settings(
            _env_file=None,
            studio_data_dir=tmp_path,
            studio_font_dir=Path("fonts"),
            studio_cache_enabled=True,
        ),
        provider,
    )
    with TestClient(app) as client:
        identity = ready(client)
        calls = provider.calls
        initial = client.get(f"/v1/documents/{identity}/review").json()
        assert client.get(f"/v1/documents/{identity}").json()["mirror_layout"]
        with app.state.sessions() as session:
            blocks = list(
                session.scalars(select(Block).where(Block.document_id == identity))
            )
            originals = {b.id: (list(b.bbox), b.style) for b in blocks}
            for block in blocks:
                assert session.get(LayoutResult, block.id).bbox == pytest.approx(
                    mirror_box(block.bbox, 400)
                )
        for region in initial["regions"]:
            assert region["translated_rects"][0] == pytest.approx(
                mirror_box(region["source_rects"][0], 400)
            )
        # Repeated renders ignore old client overrides and never flip back.
        for enabled in (False, True, False):
            response = client.post(
                f"/v1/documents/{identity}/render", json={"mirror_layout": enabled}
            )
            assert wait(client, response)["status"] in {
                "completed",
                "completed_with_issues",
            }
            with app.state.sessions() as session:
                for key, (box, _) in originals.items():
                    assert session.get(Block, key).bbox == box
                    expected = mirror_box(box, 400)
                    assert session.get(LayoutResult, key).bbox == pytest.approx(
                        expected
                    )
            with fitz.open(tmp_path / identity / "final.pdf") as pdf:
                text = pdf[0].get_text()
                assert "سلام" in text and "دنیا" in text
                assert "Hello" not in text and "World" not in text
        assert provider.calls == calls
        # Missing translations retain readable source at its mirrored location.
        with app.state.sessions() as session:
            block = session.scalar(select(Block).where(Block.document_id == identity))
            for translation in list(
                session.scalars(
                    select(Translation).where(Translation.block_id == block.id)
                )
            ):
                session.delete(translation)
            retained_id, retained_text = block.id, block.source_text
            session.get(Page, f"{identity}-p{block.page_number}").dirty = True
            session.commit()
        assert (
            wait(client, client.post(f"/v1/documents/{identity}/render"))["status"]
            == "completed_with_issues"
        )
        snapshot = client.get(f"/v1/documents/{identity}/review").json()
        retained = next(r for r in snapshot["regions"] if r["id"] == retained_id)
        assert not retained["rendered"]
        assert retained["translated_rects"][0] == pytest.approx(
            mirror_box(retained["source_rects"][0], 400)
        )
        with fitz.open(tmp_path / identity / "final.pdf") as pdf:
            assert retained_text in pdf[0].get_text()


def test_selected_repair_uses_mirrored_geometry_without_saving_it_as_source(tmp_path):
    class Repair:
        async def suggest(self, context, source, output):
            assert context["source_bbox"][0] > 200
            return RepairSuggestion(
                block_id=context["block_id"],
                action="repair",
                text="بہتر",
                font_size=10,
                reason="Improve selected wording",
            )

    app = create_app(
        Settings(
            _env_file=None,
            studio_data_dir=tmp_path,
            studio_font_dir=Path("fonts"),
        ),
        Provider(),
        repair_provider=Repair(),
    )
    with TestClient(app) as client:
        identity = ready(client)
        snapshot = client.get(f"/v1/documents/{identity}/review").json()
        region = next(r for r in snapshot["regions"] if r["source_text"] == "Hello")
        response = client.post(
            f"/v1/documents/{identity}/review/repair",
            json={
                "version": snapshot["version"],
                "request_id": "mirror-repair",
                "region_ids": [region["id"]],
                "instruction": "Improve wording",
            },
        )
        job = wait(client, response)
        assert job["payload"]["accepted"] == 1, job["payload"]
        with app.state.sessions() as session:
            block = session.get(Block, region["id"])
            assert block.bbox[0] < 100
            assert block.style["source_regions"][0][0] < 100
        with fitz.open(tmp_path / identity / "final.pdf") as pdf:
            assert "بہتر" in pdf[0].get_text()


def test_recursive_style_mirroring_is_reversible():
    style = {
        "source_regions": [[20, 10, 60, 30]],
        "table_cell_bbox": [10, 5, 100, 40],
        "underline_paths": [{"bbox": [20, 29, 60, 30], "owners": [[20, 10, 60, 30]]}],
        "source_polygon": [[20, 10], [60, 10], [60, 30]],
        "layout_policy": {"source_bbox": [20, 10, 60, 30]},
    }
    assert mirror_style(mirror_style(style, 400), 400) == style


@pytest.mark.parametrize(
    "language,script,mirrored",
    [
        ("ur", "native", True),
        ("ks", "native", True),
        ("sd-Arab", "native", True),
        ("hi", "native", False),
        ("ur", "roman", False),
    ],
)
def test_layout_is_automatic_for_every_target_script(
    tmp_path, language, script, mirrored
):
    class Echo:
        async def translate(self, text, *args):
            return {"translation": text}

    app = create_app(
        Settings(
            _env_file=None, studio_data_dir=tmp_path, studio_font_dir=Path("fonts")
        ),
        Echo(),
    )
    with TestClient(app) as client:
        upload = client.post(
            "/v1/documents", files={"file": ("source.pdf", source_pdf())}
        )
        identity = upload.json()["document_id"]
        wait(client, upload)
        job = wait(
            client,
            client.post(
                f"/v1/documents/{identity}/translations",
                json={
                    "target_language": language,
                    "script": script,
                    "mirror_layout": not mirrored,
                },
            ),
        )
        assert job["status"] in {"completed", "completed_with_issues"}, job
        assert (
            client.get(f"/v1/documents/{identity}").json()["mirror_layout"] is mirrored
        )
        schema = client.get("/openapi.json").json()
        assert (
            "mirror_layout"
            not in schema["components"]["schemas"]["TranslateRequest"]["properties"]
        )


def test_mixed_pdf_mirrors_scan_regions_and_renders_searchable_rtl(tmp_path):
    app = create_app(
        Settings(
            _env_file=None, studio_data_dir=tmp_path, studio_font_dir=Path("fonts")
        ),
        Provider(),
        ocr_provider=FakeOCR(),
    )
    with TestClient(app) as client:
        upload = client.post(
            "/v1/documents", files={"file": ("mixed.pdf", mixed_pdf())}
        )
        identity = upload.json()["document_id"]
        assert wait(client, upload)["status"] == "completed_with_issues"
        job = wait(
            client,
            client.post(
                f"/v1/documents/{identity}/translations",
                json={
                    "target_language": "ur",
                    "mirror_layout": True,
                },
            ),
        )
        assert job["status"] == "completed_with_issues", job
        with app.state.sessions() as session:
            block = next(
                b for b in session.scalars(select(Block)) if b.style.get("ocr")
            )
            box = block.bbox
            expected = mirror_box(box, 300)
            layout = session.get(LayoutResult, block.id)
            assert layout.bbox[:2] == pytest.approx(expected[:2])
            assert layout.bbox[2] == pytest.approx(expected[2])
            assert layout.bbox[3] >= expected[3]
            # The blank-space pass may grow downwards to restore readability;
            # source geometry and the RTL right-hand anchor remain unchanged.
        with (
            fitz.open(tmp_path / identity / "source.pdf") as source,
            fitz.open(tmp_path / identity / "mirrored-source.pdf") as reference,
        ):
            a = source[1].get_pixmap(clip=box, alpha=False)
            b = reference[1].get_pixmap(clip=expected, alpha=False)
            delta = np.abs(
                np.frombuffer(a.samples, np.uint8).astype(int)
                - np.frombuffer(b.samples, np.uint8).astype(int)
            )
            assert delta.mean() < 3
        with fitz.open(tmp_path / identity / "final.pdf") as pdf:
            assert "سلام" in pdf[1].get_text()


def test_rotated_pages_fail_explicitly_instead_of_mirroring_wrong_coordinates(tmp_path):
    storage = Storage(tmp_path)
    with fitz.open(stream=source_pdf(), filetype="pdf") as pdf:
        pdf[0].set_rotation(90)
        pdf.save(storage.path("doc", "source.pdf"))
    from app.config import StudioError

    with pytest.raises(StudioError) as error:
        render_source(
            storage, "doc", [N(number=1, metadata_json={"mirror_layout": True})], []
        )
    assert error.value.code == "mirror_rotation_unsupported"
    provider = Provider()
    with TestClient(
        create_app(
            Settings(
                _env_file=None,
                studio_data_dir=tmp_path / "api",
                studio_font_dir=Path("fonts"),
            ),
            provider,
        )
    ) as client:
        upload = client.post(
            "/v1/documents",
            files={
                "file": ("rotated.pdf", storage.path("doc", "source.pdf").read_bytes()),
            },
        )
        identity = upload.json()["document_id"]
        assert wait(client, upload)["status"] == "completed"
        job = wait(
            client,
            client.post(
                f"/v1/documents/{identity}/translations",
                json={
                    "target_language": "ur",
                },
            ),
        )
        assert job["status"] == "failed"
        assert job["error_code"] == "mirror_rotation_unsupported"
        assert provider.calls == 0


@pytest.mark.parametrize("mirror", [False, True])
@pytest.mark.parametrize("hidden_mode", ["opacity", "invisible"])
def test_hidden_text_image_pdf_matches_plain_scan_pixels_without_ghosts(
    tmp_path, mirror, hidden_mode
):
    class Translate:
        async def translate(self, text, language, script):
            return {
                "translation": text.replace(
                    "Hello", "سلام" if language == "ur" else "Welcome"
                )
            }

    results = []
    for name, mode in (("scan", None), ("hidden", hidden_mode)):
        folder = tmp_path / name
        app = create_app(
            Settings(
                _env_file=None,
                studio_data_dir=folder,
                studio_font_dir=Path("fonts"),
                studio_ocr_dpi=72,
            ),
            Translate(),
            ocr_provider=FakeOCR(),
        )
        with TestClient(app) as client:
            upload = client.post(
                "/v1/documents", files={"file": ("input.pdf", image_backed_pdf(mode))}
            )
            identity = upload.json()["document_id"]
            assert wait(client, upload)["status"] == "completed_with_issues"
            job = wait(
                client,
                client.post(
                    f"/v1/documents/{identity}/translations",
                    json={
                        "target_language": "ur" if mirror else "en",
                    },
                ),
            )
            assert job["status"] == "completed_with_issues", job
            with fitz.open(folder / identity / "final.pdf") as pdf:
                assert ("سلام" if mirror else "Welcome") in pdf[0].get_text()
                assert "Hello" not in pdf[0].get_text()
                results.append(
                    np.frombuffer(
                        pdf[0].get_pixmap(alpha=False).samples, np.uint8
                    ).copy()
                )
    difference = np.abs(results[0].astype(int) - results[1].astype(int))
    assert difference.mean() < 0.1


def test_old_digital_extraction_of_image_backed_text_requires_fresh_ocr(tmp_path):
    from app.config import StudioError

    storage = Storage(tmp_path)
    storage.path("doc", "source.pdf").write_bytes(image_backed_pdf("opacity"))
    with pytest.raises(StudioError) as error:
        render_source(
            storage,
            "doc",
            [
                N(
                    number=1,
                    metadata_json={
                        "mirror_layout": True,
                        "extraction_method": "digital",
                    },
                )
            ],
            [],
        )
    assert error.value.code == "ocr_reinspection_required"
    assert not storage.path("doc", "mirrored-source.pdf").exists()
