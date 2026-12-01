from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

import pymupdf as fitz

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RenderedPage:
    page_number: int  # 1-indexed 原始實體頁碼
    image_path: Path
    width: int
    height: int


def render_pdf_to_images(pdf_path: Path, output_dir: Path, dpi: int = 200) -> list[RenderedPage]:
    """使用 PyMuPDF 將 PDF 逐頁渲染為指定 DPI 之 PNG 暫存圖檔，保留 1-indexed 原始頁碼。"""
    output_dir.mkdir(parents=True, exist_ok=True)
    rendered_pages: list[RenderedPage] = []

    try:
        with fitz.open(pdf_path) as doc:
            total_pages = len(doc)
            if total_pages == 0:
                raise ValueError(f"PDF 頁數為 0: {pdf_path}")

            zoom = dpi / 72.0
            matrix = fitz.Matrix(zoom, zoom)

            for idx in range(total_pages):
                page_num = idx + 1
                page = doc.load_page(idx)
                pix = page.get_pixmap(matrix=matrix, alpha=False)
                img_path = output_dir / f"page_{page_num:04d}.png"
                pix.save(str(img_path))
                rendered_pages.append(
                    RenderedPage(
                        page_number=page_num,
                        image_path=img_path,
                        width=pix.width,
                        height=pix.height,
                    )
                )
                logger.debug(
                    "已渲染第 %d/%d 頁 (%dx%d px): %s",
                    page_num,
                    total_pages,
                    pix.width,
                    pix.height,
                    img_path.name,
                )
    except (RuntimeError, OSError, ValueError) as exc:
        logger.error("PDF 轉圖失敗 (%s): %s", pdf_path, exc)
        raise

    logger.info("完成 PDF 轉圖：%s（共 %d 頁，%d DPI）", pdf_path.name, len(rendered_pages), dpi)
    return rendered_pages
