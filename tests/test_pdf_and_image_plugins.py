"""Comprehensive API and functional tests for pdf-toolkit (BentoPDF coverage) and image-studio plugins."""

from __future__ import annotations

import base64
import io
import json
import zipfile

import pymupdf
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw


def _make_pdf_bytes(num_pages: int = 2, *, with_image: bool = False, with_form: bool = False, text_prefix: str = "测试页面") -> bytes:
    doc = pymupdf.open()
    for i in range(num_pages):
        p = doc.new_page(width=595, height=842)
        p.insert_text((72, 72), f"{text_prefix} #{i + 1}", fontname="china-ss", fontsize=14)
        if with_image and i == 0:
            im = Image.new("RGB", (600, 400), color=(40, 120, 200))
            draw = ImageDraw.Draw(im)
            draw.rectangle([50, 50, 550, 350], fill=(230, 90, 60))
            buf = io.BytesIO()
            im.save(buf, format="PNG")
            p.insert_image(pymupdf.Rect(72, 120, 472, 380), stream=buf.getvalue())
        if with_form and i == 0:
            w = pymupdf.Widget()
            w.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
            w.field_name = "reviewer"
            w.field_value = "初始填写人"
            w.rect = pymupdf.Rect(72, 420, 280, 450)
            p.add_widget(w)
    doc.set_toc([[1, f"第一章 {text_prefix}", 1]])
    out = doc.tobytes()
    doc.close()
    return out


def _make_png_bytes(width: int = 240, height: int = 160, color: tuple[int, int, int, int] = (30, 144, 255, 255)) -> bytes:
    im = Image.new("RGBA", (width, height), color)
    draw = ImageDraw.Draw(im)
    draw.rectangle([20, 20, width - 20, height - 20], fill=(255, 200, 50, 255))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def test_pdf_and_image_plugins_auth_and_enable_guard(client: TestClient, auth_headers: dict[str, str]):
    assert client.get("/api/v1/plugins/pdf-toolkit/history").status_code == 401
    assert client.get("/api/v1/plugins/image-studio/history").status_code == 401

    assert client.post("/api/v1/plugins/pdf-toolkit/disable", headers=auth_headers).status_code == 200
    assert client.get("/api/v1/plugins/pdf-toolkit/history", headers=auth_headers).status_code == 403
    assert client.post("/api/v1/plugins/pdf-toolkit/enable", headers=auth_headers).status_code == 200
    assert client.get("/api/v1/plugins/pdf-toolkit/history", headers=auth_headers).status_code == 200


def test_pdf_toolkit_bentopdf_full_feature_suite(client: TestClient, auth_headers: dict[str, str]):
    pdf_a = _make_pdf_bytes(2, with_image=True, text_prefix="文档A")
    pdf_b = _make_pdf_bytes(2, text_prefix="文档B")
    pdf_form = _make_pdf_bytes(1, with_form=True, text_prefix="表单页")

    # 1. Inspect + render-page (PDF viewer)
    ins = client.post(
        "/api/v1/plugins/pdf-toolkit/inspect",
        headers=auth_headers,
        files={"file": ("doc_a.pdf", pdf_a, "application/pdf")},
    )
    assert ins.status_code == 200
    idata = ins.json()["data"]
    assert idata["page_count"] == 2
    assert len(idata["pages"]) == 2
    assert len(idata["toc"]) == 1

    rpage = client.post(
        "/api/v1/plugins/pdf-toolkit/render-page",
        headers=auth_headers,
        files={"file": ("doc_a.pdf", pdf_a, "application/pdf")},
        data={"page": "2", "dpi": "100"},
    )
    assert rpage.status_code == 200
    assert rpage.json()["data"]["image_b64"].startswith("data:image/png;base64,")

    # 2. Organize: merge (with bookmarks), split, extract, delete_pages, reorder_rotate, nup
    merged = client.post(
        "/api/v1/plugins/pdf-toolkit/organize",
        headers=auth_headers,
        files=[
            ("files", ("a.pdf", pdf_a, "application/pdf")),
            ("files", ("b.pdf", pdf_b, "application/pdf")),
        ],
        data={"action": "merge", "keep_bookmarks": "true"},
    )
    assert merged.status_code == 200 and merged.json()["data"]["page_count"] == 4
    merged_bytes = client.get(merged.json()["data"]["download_url"], headers=auth_headers).content
    mdoc = pymupdf.open(stream=merged_bytes, filetype="pdf")
    assert len(mdoc.get_toc()) == 2 and mdoc.get_toc()[1][2] == 3
    mdoc.close()

    split_res = client.post(
        "/api/v1/plugins/pdf-toolkit/organize",
        headers=auth_headers,
        files=[("files", ("merged.pdf", merged_bytes, "application/pdf"))],
        data={"action": "split", "split_chunk": "2"},
    )
    assert split_res.status_code == 200 and split_res.json()["data"]["parts"] == 2
    split_zip = client.get(split_res.json()["data"]["download_url"], headers=auth_headers).content
    with zipfile.ZipFile(io.BytesIO(split_zip)) as zf:
        assert len(zf.namelist()) == 2

    ext_res = client.post(
        "/api/v1/plugins/pdf-toolkit/organize",
        headers=auth_headers,
        files=[("files", ("merged.pdf", merged_bytes, "application/pdf"))],
        data={"action": "extract", "page_spec": "1, 3-4"},
    )
    assert ext_res.status_code == 200 and ext_res.json()["data"]["page_count"] == 3

    del_res = client.post(
        "/api/v1/plugins/pdf-toolkit/organize",
        headers=auth_headers,
        files=[("files", ("merged.pdf", merged_bytes, "application/pdf"))],
        data={"action": "delete_pages", "page_spec": "2, 4"},
    )
    assert del_res.status_code == 200 and del_res.json()["data"]["page_count"] == 2

    reord_res = client.post(
        "/api/v1/plugins/pdf-toolkit/organize",
        headers=auth_headers,
        files=[("files", ("merged.pdf", merged_bytes, "application/pdf"))],
        data={"action": "reorder_rotate", "order_spec": "4,2,1", "rotations_json": json.dumps({"all": 90})},
    )
    assert reord_res.status_code == 200 and reord_res.json()["data"]["page_count"] == 3

    nup_res = client.post(
        "/api/v1/plugins/pdf-toolkit/organize",
        headers=auth_headers,
        files=[("files", ("merged.pdf", merged_bytes, "application/pdf"))],
        data={"action": "nup", "nup_layout": "4", "landscape": "true", "draw_border": "true"},
    )
    assert nup_res.status_code == 200 and nup_res.json()["data"]["page_count"] == 1

    # 3. Edit: page_numbers, watermark, header_footer, crop, color_transform, fill_flatten, sign
    for act, extra_data in [
        ("page_numbers", {"position": "bottom-right", "format_tpl": "P.{n}/{total}"}),
        ("watermark", {"watermark_text": "机密中文水印", "opacity": "0.3", "tiled": "true"}),
        ("header_footer", {"header_text": "页眉标题", "footer_text": "第{n}页", "divider": "true"}),
        ("crop", {"top_pct": "5", "right_pct": "5", "bottom_pct": "5", "left_pct": "5"}),
        ("color_transform", {"color_mode": "invert"}),
        ("sign", {"stamp_text": "已核验签章", "sign_page": "1"}),
    ]:
        er = client.post(
            "/api/v1/plugins/pdf-toolkit/edit",
            headers=auth_headers,
            files={"file": ("a.pdf", pdf_a, "application/pdf")},
            data={"action": act, **extra_data},
        )
        assert er.status_code == 200, f"edit {act} failed: {er.text}"
        assert er.json()["data"]["page_count"] == 2

    # Sign with PNG signature data URL
    sig_b64 = "data:image/png;base64," + base64.b64encode(_make_png_bytes(120, 50)).decode("ascii")
    sig_img_res = client.post(
        "/api/v1/plugins/pdf-toolkit/edit",
        headers=auth_headers,
        files={"file": ("a.pdf", pdf_a, "application/pdf")},
        data={"action": "sign", "signature_b64": sig_b64, "sign_page": "1"},
    )
    assert sig_img_res.status_code == 200

    # Form fill & flatten
    ff_ins = client.post(
        "/api/v1/plugins/pdf-toolkit/inspect",
        headers=auth_headers,
        files={"file": ("form.pdf", pdf_form, "application/pdf")},
    )
    assert ff_ins.json()["data"]["form_fields"][0]["name"] == "reviewer"
    ff_res = client.post(
        "/api/v1/plugins/pdf-toolkit/edit",
        headers=auth_headers,
        files={"file": ("form.pdf", pdf_form, "application/pdf")},
        data={"action": "fill_flatten", "fields_json": json.dumps({"reviewer": "李四已审批"}), "flatten": "true"},
    )
    assert ff_res.status_code == 200
    ff_bytes = client.get(ff_res.json()["data"]["download_url"], headers=auth_headers).content
    fdoc = pymupdf.open(stream=ff_bytes, filetype="pdf")
    assert len(list(fdoc[0].widgets())) == 0
    fdoc.close()

    # 4. Convert: images_to_pdf, text_to_pdf, pdf_to_images, pdf_to_markdown, extract_images
    i2p = client.post(
        "/api/v1/plugins/pdf-toolkit/convert/images-to-pdf",
        headers=auth_headers,
        files=[
            ("files", ("p1.png", _make_png_bytes(200, 140), "image/png")),
            ("files", ("p2.png", _make_png_bytes(140, 200), "image/png")),
        ],
        data={"page_size": "a4", "margin_pt": "16"},
    )
    assert i2p.status_code == 200 and i2p.json()["data"]["page_count"] == 2

    t2p = client.post(
        "/api/v1/plugins/pdf-toolkit/convert/text-to-pdf",
        headers=auth_headers,
        json={"title": "中文周报导出", "content": "# 第一部分\n\n- 完成 PDF 工具箱\n- 完成图片工坊", "is_html": False},
    )
    assert t2p.status_code == 200 and t2p.json()["data"]["page_count"] >= 1
    t2p_job = t2p.json()["data"]

    p2i = client.post(
        "/api/v1/plugins/pdf-toolkit/convert/from-pdf",
        headers=auth_headers,
        files={"file": ("a.pdf", pdf_a, "application/pdf")},
        data={"mode": "images", "img_format": "png", "dpi": "100"},
    )
    assert p2i.status_code == 200 and p2i.json()["data"]["mime_type"] == "application/zip"

    p2md = client.post(
        "/api/v1/plugins/pdf-toolkit/convert/from-pdf",
        headers=auth_headers,
        files={"file": ("a.pdf", pdf_a, "application/pdf")},
        data={"mode": "markdown"},
    )
    assert p2md.status_code == 200 and "文档A" in p2md.json()["data"]["text_content"]

    ex_imgs = client.post(
        "/api/v1/plugins/pdf-toolkit/convert/from-pdf",
        headers=auth_headers,
        files={"file": ("a.pdf", pdf_a, "application/pdf")},
        data={"mode": "extract_images"},
    )
    assert ex_imgs.status_code == 200 and ex_imgs.json()["data"]["image_count"] == 1

    # 5. Security & Optimize: compress, encrypt, decrypt, metadata
    comp = client.post(
        "/api/v1/plugins/pdf-toolkit/security",
        headers=auth_headers,
        files={"file": ("a.pdf", pdf_a, "application/pdf")},
        data={"action": "compress", "level": "high"},
    )
    assert comp.status_code == 200

    enc = client.post(
        "/api/v1/plugins/pdf-toolkit/security",
        headers=auth_headers,
        files={"file": ("a.pdf", pdf_a, "application/pdf")},
        data={"action": "encrypt", "user_password": "secret42", "allow_print": "true", "allow_copy": "false"},
    )
    assert enc.status_code == 200
    enc_bytes = client.get(enc.json()["data"]["download_url"], headers=auth_headers).content
    # Inspect without password returns locked=True
    locked_ins = client.post(
        "/api/v1/plugins/pdf-toolkit/inspect",
        headers=auth_headers,
        files={"file": ("enc.pdf", enc_bytes, "application/pdf")},
    )
    assert locked_ins.json()["data"]["locked"] is True

    dec = client.post(
        "/api/v1/plugins/pdf-toolkit/security",
        headers=auth_headers,
        files={"file": ("enc.pdf", enc_bytes, "application/pdf")},
        data={"action": "decrypt", "password": "secret42"},
    )
    assert dec.status_code == 200 and dec.json()["data"]["is_encrypted"] is False

    meta = client.post(
        "/api/v1/plugins/pdf-toolkit/security",
        headers=auth_headers,
        files={"file": ("a.pdf", pdf_a, "application/pdf")},
        data={"action": "metadata", "meta_title": "新标题", "meta_author": "测试作者"},
    )
    assert meta.status_code == 200 and meta.json()["data"]["metadata"]["author"] == "测试作者"

    # 6. Save to vault (with attachment) + clear history
    sv = client.post(
        "/api/v1/plugins/pdf-toolkit/save-to-vault",
        headers=auth_headers,
        json={"job_id": t2p_job["job_id"], "target": "knowledge", "title": "归档PDF知识文档"},
    )
    assert sv.status_code == 201 and sv.json()["data"]["attachment_id"]

    clr = client.delete("/api/v1/plugins/pdf-toolkit/history", headers=auth_headers)
    assert clr.status_code == 200
    assert client.get("/api/v1/plugins/pdf-toolkit/history", headers=auth_headers).json()["data"]["total"] == 0


def test_image_studio_full_feature_suite(client: TestClient, auth_headers: dict[str, str]):
    # Build sample JPEG with synthetic EXIF tags
    im_exif = Image.new("RGB", (320, 200), (80, 150, 220))
    exif_obj = im_exif.getexif()
    exif_obj[271] = "TestCamCorp"
    exif_obj[272] = "CamX-100"
    ebuf = io.BytesIO()
    im_exif.save(ebuf, format="JPEG", exif=exif_obj.tobytes(), quality=95)
    jpg_with_exif = ebuf.getvalue()

    png_alpha = _make_png_bytes(300, 180, color=(20, 100, 220, 180))

    # 1. Inspect EXIF
    ins = client.post(
        "/api/v1/plugins/image-studio/inspect",
        headers=auth_headers,
        files={"file": ("photo.jpg", jpg_with_exif, "image/jpeg")},
    )
    assert ins.status_code == 200
    idata = ins.json()["data"]
    assert idata["has_exif"] is True and idata["exif"].get("Make") == "TestCamCorp"

    # 2. Convert & Compress (RGBA PNG -> WebP and JPEG)
    conv_webp = client.post(
        "/api/v1/plugins/image-studio/convert",
        headers=auth_headers,
        files={"file": ("shot.png", png_alpha, "image/png")},
        data={"target_format": "webp", "quality": "80", "max_side": "240"},
    )
    assert conv_webp.status_code == 200
    cw = conv_webp.json()["data"]
    assert cw["width"] == 240 and cw["filename"].endswith(".webp")
    assert client.get(cw["download_url"], headers=auth_headers).status_code == 200

    # 3. Transform (1:1 center crop + rotate 90 + resize 128x128)
    tr = client.post(
        "/api/v1/plugins/image-studio/transform",
        headers=auth_headers,
        files={"file": ("shot.png", png_alpha, "image/png")},
        data={"crop_aspect": "1:1", "rotate_deg": "90", "width": "128", "height": "128", "flip_h": "true", "target_format": "png"},
    )
    assert tr.status_code == 200
    assert tr.json()["data"]["width"] == 128 and tr.json()["data"]["height"] == 128

    # 4. Beautify (Chinese watermark + sepia filter + rounded corners + padding frame)
    bt = client.post(
        "/api/v1/plugins/image-studio/beautify",
        headers=auth_headers,
        files={"file": ("shot.png", png_alpha, "image/png")},
        data={
            "filter_preset": "sepia",
            "watermark_text": "中文图片水印",
            "wm_position": "tiled",
            "corner_radius": "20",
            "frame_padding": "16",
            "target_format": "png",
        },
    )
    assert bt.status_code == 200
    bt_job = bt.json()["data"]
    assert bt_job["width"] == 332 and bt_job["height"] == 212

    # 5. Compose: stitch vertical, split_grid 2x2, strip_exif, to_pdf
    st = client.post(
        "/api/v1/plugins/image-studio/compose",
        headers=auth_headers,
        files=[
            ("files", ("p1.png", png_alpha, "image/png")),
            ("files", ("p2.png", _make_png_bytes(150, 120), "image/png")),
        ],
        data={"action": "stitch", "direction": "vertical", "gap": "10", "target_format": "png"},
    )
    assert st.status_code == 200 and st.json()["data"]["height"] > 180

    sp = client.post(
        "/api/v1/plugins/image-studio/compose",
        headers=auth_headers,
        files=[("files", ("p1.png", png_alpha, "image/png"))],
        data={"action": "split_grid", "grid_dim": "2", "target_format": "png"},
    )
    assert sp.status_code == 200 and sp.json()["data"]["tile_count"] == 4
    sp_zip = client.get(sp.json()["data"]["download_url"], headers=auth_headers).content
    with zipfile.ZipFile(io.BytesIO(sp_zip)) as zf:
        assert len(zf.namelist()) == 4

    clean = client.post(
        "/api/v1/plugins/image-studio/compose",
        headers=auth_headers,
        files=[("files", ("photo.jpg", jpg_with_exif, "image/jpeg"))],
        data={"action": "strip_exif", "target_format": "jpg"},
    )
    assert clean.status_code == 200
    clean_bytes = client.get(clean.json()["data"]["download_url"], headers=auth_headers).content
    re_ins = client.post(
        "/api/v1/plugins/image-studio/inspect",
        headers=auth_headers,
        files={"file": ("clean.jpg", clean_bytes, "image/jpeg")},
    )
    assert re_ins.json()["data"]["has_exif"] is False

    topdf = client.post(
        "/api/v1/plugins/image-studio/compose",
        headers=auth_headers,
        files=[("files", ("p1.png", png_alpha, "image/png"))],
        data={"action": "to_pdf"},
    )
    assert topdf.status_code == 200 and topdf.json()["data"]["mime_type"] == "application/pdf"

    # 6. Save to vault & clear history
    sv = client.post(
        "/api/v1/plugins/image-studio/save-to-vault",
        headers=auth_headers,
        json={"job_id": bt_job["job_id"], "target": "record", "title": "美化截图归档"},
    )
    assert sv.status_code == 201 and sv.json()["data"]["attachment_id"]

    assert client.delete("/api/v1/plugins/image-studio/history", headers=auth_headers).status_code == 200
    assert client.get("/api/v1/plugins/image-studio/history", headers=auth_headers).json()["data"]["total"] == 0
