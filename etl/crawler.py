from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass
from datetime import date
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin

import httpx
import psycopg

from config import Settings

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class DiscoveredPdf:
    meeting_title: str
    meeting_date: date | None
    source_url: str
    file_path: Path
    file_hash: str


class _PdfLinkParser(HTMLParser):
    """簡易 HTML 解析器：預留給遠端一致性會議網頁提取 PDF 連結。"""

    def __init__(self) -> None:
        super().__init__()
        self.links: list[tuple[str, str]] = []
        self._current_href: str | None = None
        self._text_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "a":
            href = dict(attrs).get("href")
            if href and ".pdf" in href.lower():
                self._current_href = href
                self._text_parts = []

    def handle_data(self, data: str) -> None:
        if self._current_href is not None:
            self._text_parts.append(data.strip())

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "a" and self._current_href is not None:
            label = "".join(self._text_parts).strip()
            self.links.append((self._current_href, label))
            self._current_href = None
            self._text_parts = []


def compute_sha256(file_path: Path) -> str:
    hasher = hashlib.sha256()
    with file_path.open("rb") as f:
        while chunk := f.read(65536):
            hasher.update(chunk)
    return hasher.hexdigest()


def parse_date_from_text(text: str) -> date | None:
    """從檔名或標題解析西元日期或民國日期（如 2021-05-18、20210518、110年5月18日、1100518）。"""
    # 1. 西元 YYYY-MM-DD 或 YYYY_MM_DD 或 YYYY.MM.DD
    m_iso = re.search(r"(20\d{2})[-_./年](\d{1,2})[-_./月](\d{1,2})", text)
    if m_iso:
        try:
            return date(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3)))
        except ValueError:
            pass

    # 2. 西元緊湊格式 YYYYMMDD
    m_compact = re.search(r"(?<!\d)(20\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?!\d)", text)
    if m_compact:
        try:
            return date(int(m_compact.group(1)), int(m_compact.group(2)), int(m_compact.group(3)))
        except ValueError:
            pass

    # 3. 民國年格式：例如 110年05月18日、95年6月12日、98_04_29、94-2-1、98.4.15
    m_roc = re.search(r"(?<!\d)(\d{2,3})(?:年|[-_./])(\d{1,2})(?:月|[-_./])(\d{1,2})日?(?!\d)", text)
    if m_roc:
        year = 1911 + int(m_roc.group(1))
        if 1995 <= year <= 2035:
            try:
                return date(year, int(m_roc.group(2)), int(m_roc.group(3)))
            except ValueError:
                pass

    return None


def fetch_existing_hashes_and_urls(database_url: str) -> tuple[set[str], set[str]]:
    """查詢資料庫已存在之檔案雜湊與來源 URL，避免重複解析。"""
    hashes: set[str] = set()
    urls: set[str] = set()
    try:
        with psycopg.connect(database_url, connect_timeout=10) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT file_hash, source_url FROM meetings;")
                for f_hash, s_url in cur.fetchall():
                    if f_hash:
                        hashes.add(f_hash)
                    if s_url:
                        urls.add(s_url)
    except psycopg.Error as exc:
        logger.error("讀取既有會議雜湊清單失敗: %s", exc)
        raise
    return hashes, urls


def download_remote_pdfs(settings: Settings, existing_urls: set[str]) -> list[Path]:
    """預留遠端爬蟲介面：當 CRAWLER_TARGET_URL 有設定時，自動抓取新 PDF 至本地目錄。"""
    if not settings.crawler_target_url:
        logger.info("未設定 CRAWLER_TARGET_URL，略過遠端網頁爬取，僅掃描本地資料夾。")
        return []

    settings.pdf_source_dir.mkdir(parents=True, exist_ok=True)
    downloaded: list[Path] = []

    try:
        with httpx.Client(timeout=30.0, follow_redirects=True) as client:
            resp = client.get(settings.crawler_target_url)
            resp.raise_for_status()
            parser = _PdfLinkParser()
            parser.feed(resp.text)

            for href, label in parser.links:
                full_url = urljoin(settings.crawler_target_url, href)
                if full_url in existing_urls:
                    continue
                safe_name = re.sub(r'[<>:"/\\|?*]', "_", label or Path(href).stem)
                if not safe_name.lower().endswith(".pdf"):
                    safe_name = f"{safe_name}.pdf"
                dest = settings.pdf_source_dir / safe_name
                if dest.exists():
                    continue
                logger.info("下載遠端會議紀錄 PDF: %s -> %s", full_url, dest)
                pdf_resp = client.get(full_url)
                pdf_resp.raise_for_status()
                dest.write_bytes(pdf_resp.content)
                downloaded.append(dest)
    except httpx.HTTPError as exc:
        logger.error("遠端爬蟲連線失敗 (%s): %s", settings.crawler_target_url, exc)

    return downloaded


def discover_pending_pdfs(
    settings: Settings,
    specific_pdf: Path | None = None,
    force: bool = False,
) -> list[DiscoveredPdf]:
    """掃描本地匯入資料夾（及選用遠端爬蟲），透過 SHA-256 雜湊過濾已入庫檔案。"""
    existing_hashes: set[str] = set()
    existing_urls: set[str] = set()
    if not force:
        existing_hashes, existing_urls = fetch_existing_hashes_and_urls(settings.database_url)

    if specific_pdf is not None:
        candidate_files = [specific_pdf.resolve()]
    else:
        settings.pdf_source_dir.mkdir(parents=True, exist_ok=True)
        download_remote_pdfs(settings, existing_urls)
        candidate_files = sorted(settings.pdf_source_dir.glob("*.pdf"))

    discovered: list[DiscoveredPdf] = []
    for pdf_path in candidate_files:
        if not pdf_path.is_file():
            logger.warning("找不到指定 PDF 檔案: %s", pdf_path)
            continue

        file_hash = compute_sha256(pdf_path)
        source_url = f"local://{pdf_path.name}"

        if not force and (file_hash in existing_hashes or source_url in existing_urls):
            logger.info("略過已入庫檔案 (SHA-256 命中): %s", pdf_path.name)
            continue

        stem = pdf_path.stem
        clean_title = re.sub(r"^\d{4}[-_./]\d{1,2}[-_./]\d{1,2}[-_\s]*", "", stem).strip()
        # 優先從標題內的實際開會日期解析（如 113年10月01日、94-2-1），若無則退回檔名前綴發布日期
        inferred_date = parse_date_from_text(clean_title) if clean_title else None
        if inferred_date is None:
            inferred_date = parse_date_from_text(stem)
        if not clean_title:
            clean_title = stem

        discovered.append(
            DiscoveredPdf(
                meeting_title=clean_title,
                meeting_date=inferred_date,
                source_url=source_url,
                file_path=pdf_path.resolve(),
                file_hash=file_hash,
            )
        )

    return discovered
