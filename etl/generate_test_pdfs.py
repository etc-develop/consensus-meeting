from __future__ import annotations

import logging
from pathlib import Path

import pymupdf as fitz

from config import Settings

logger = logging.getLogger(__name__)


def _find_cjk_font() -> str | None:
    candidates = [
        Path("C:/Windows/Fonts/msjh.ttc"),
        Path("C:/Windows/Fonts/mingliu.ttc"),
        Path("C:/Windows/Fonts/kaiu.ttf"),
    ]
    for p in candidates:
        if p.exists():
            return str(p)
    return None


def _draw_text_block(
    page: fitz.Page,
    rect: fitz.Rect,
    text: str,
    font_file: str | None,
    fontsize: float = 11.5,
    color: tuple[float, float, float] = (0.05, 0.05, 0.05),
) -> None:
    if font_file:
        page.insert_font(fontname="cjk", fontfile=font_file)
        page.insert_textbox(
            rect,
            text,
            fontsize=fontsize,
            fontname="cjk",
            color=color,
            lineheight=1.45,
        )
    else:
        page.insert_textbox(
            rect,
            text,
            fontsize=fontsize,
            fontname="china-t",
            color=color,
            lineheight=1.45,
        )


def _draw_official_letter_page(doc: fitz.Document, font_file: str | None, doc_no: str, date_roc: str, subject: str) -> None:
    page = doc.new_page(width=595, height=842)
    letter_text = (
        "內政部國土管理署（營建署） 函\n\n"
        "機關地址：105404 臺北市松山區八德路2段342號\n"
        "傳真：(02)8771-2709\n\n"
        "受文者：各直轄市、縣（市）政府建築主管機關、中華民國全國建築師公會\n"
        f"發文日期：中華民國{date_roc}\n"
        f"發文字號：{doc_no}\n"
        "速別：普通件\n"
        "密等及解密條件或保密期限：普通\n"
        "附件：如主旨（隨文檢附會議紀錄乙份）\n\n"
        f"主旨：檢送本署召開「{subject}」會議紀錄乙份，請查照並轉知所屬依決議事項辦理。\n\n"
        "說明：\n"
        "一、依據本署年度建築技術法規執行疑義研商作業要點辦理。\n"
        "二、旨揭會議紀錄業經與會專家學者及各地方政府代表確認完竣。\n\n"
        "正本：臺北市政府都市發展局、新北市政府工務局、臺中市政府都市發展局、高雄市政府工務局\n"
        "副本：本署建築管理組（含附件）"
    )
    _draw_text_block(page, fitz.Rect(55, 60, 540, 760), letter_text, font_file, fontsize=12.0)
    # 模擬紅色機關印信外框
    stamp_rect = fitz.Rect(390, 620, 505, 735)
    page.draw_rect(stamp_rect, color=(0.8, 0.15, 0.15), width=2.2)
    _draw_text_block(
        page,
        fitz.Rect(402, 645, 495, 720),
        "機關印信\n騎縫章戳",
        font_file,
        fontsize=15.0,
        color=(0.8, 0.15, 0.15),
    )


def _draw_complex_table_and_diagram(page: fitz.Page, top_y: float, font_file: str | None, caption: str) -> None:
    _draw_text_block(
        page,
        fitz.Rect(55, top_y, 540, top_y + 28),
        caption,
        font_file,
        fontsize=10.5,
        color=(0.1, 0.2, 0.45),
    )
    table_top = top_y + 28
    cols = [55, 145, 240, 340, 440, 540]
    rows = [table_top + i * 26 for i in range(6)]

    for r in rows:
        page.draw_line(fitz.Point(cols[0], r), fitz.Point(cols[-1], r), color=(0.2, 0.2, 0.2), width=0.8)
    for c in cols:
        page.draw_line(fitz.Point(c, rows[0]), fitz.Point(c, rows[-1]), color=(0.2, 0.2, 0.2), width=0.8)

    headers = ["管線類別", "貫穿孔徑(mm)", "防火時效(hr)", "阻火膨脹倍率", "CNS 15814等級"]
    sample_rows = [
        ["金屬給水管", "DN50 ~ DN150", "2.0 (F/T)", ">= 8.5x", "A級耐火填塞"],
        ["PVC/HDPE管", "DN40 ~ DN110", "2.0 (F/T)", ">= 15.0x", "A級附阻火圈"],
        ["匯流排槽", "200 x 100", "2.0 (F) / 1.0 (T)", ">= 10.0x", "B級複合封堵"],
        ["光電直流管槽", "DN25 ~ DN80", "2.0 (F/T)", ">= 12.0x", "A級耐高溫矽膠"],
    ]
    for i, h in enumerate(headers):
        _draw_text_block(page, fitz.Rect(cols[i] + 4, rows[0] + 4, cols[i + 1] - 2, rows[1] - 2), h, font_file, fontsize=8.5)
    for r_idx, row_vals in enumerate(sample_rows, start=1):
        for c_idx, val in enumerate(row_vals):
            _draw_text_block(
                page,
                fitz.Rect(cols[c_idx] + 4, rows[r_idx] + 4, cols[c_idx + 1] - 2, rows[r_idx + 1] - 2),
                val,
                font_file,
                fontsize=8.0,
            )

    # 繪製工程剖面示意圖
    diag_rect = fitz.Rect(55, rows[-1] + 18, 540, rows[-1] + 145)
    page.draw_rect(diag_rect, color=(0.25, 0.25, 0.25), fill=(0.96, 0.97, 0.98), width=1.0)
    page.draw_rect(fitz.Rect(240, rows[-1] + 28, 350, rows[-1] + 135), color=(0.4, 0.4, 0.4), fill=(0.82, 0.82, 0.82))
    page.draw_rect(fitz.Rect(110, rows[-1] + 68, 480, rows[-1] + 95), color=(0.1, 0.4, 0.7), fill=(0.75, 0.88, 0.98))
    page.draw_circle(fitz.Point(240, rows[-1] + 81), 16, color=(0.85, 0.2, 0.1), width=2.0)
    page.draw_circle(fitz.Point(350, rows[-1] + 81), 16, color=(0.85, 0.2, 0.1), width=2.0)
    _draw_text_block(
        page,
        fitz.Rect(68, rows[-1] + 25, 230, rows[-1] + 62),
        "【工程剖面示意圖】\nRC防火牆體貫穿部雙側阻火圈配置",
        font_file,
        fontsize=8.5,
    )


def _rasterize_as_scanned_pdf(src_doc: fitz.Document, out_path: Path) -> None:
    """將向量 PDF 轉為帶微幅底色之 160 DPI 影像型 PDF，模擬 2012 年歷史掃描檔。"""
    scanned_doc = fitz.open()
    mat = fitz.Matrix(160 / 72.0, 160 / 72.0)
    for page in src_doc:
        pix = page.get_pixmap(matrix=mat, alpha=False)
        img_page = scanned_doc.new_page(width=page.rect.width, height=page.rect.height)
        img_page.insert_image(page.rect, pixmap=pix)
    scanned_doc.save(str(out_path))
    scanned_doc.close()


def create_all_test_pdfs(output_dir: Path) -> list[Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    font_file = _find_cjk_font()
    created: list[Path] = []

    # =========================================================================
    # PDF 1: 2012-06-15 (模擬舊掃描檔 + 前置公文函 + 2筆提案)
    # =========================================================================
    pdf1_path = output_dir / "2012-06-15_第18次建築技術與防火避難一致性會議紀錄.pdf"
    doc1 = fitz.open()
    _draw_official_letter_page(
        doc1,
        font_file,
        doc_no="營署建管字第1012914082號",
        date_roc="101年6月15日",
        subject="第18次建築技術與防火避難一致性會議",
    )

    p2 = doc1.new_page(width=595, height=842)
    _draw_text_block(
        p2,
        fitz.Rect(55, 55, 540, 780),
        (
            "第18次建築技術與防火避難一致性會議紀錄\n"
            "開會日期：中華民國101年6月15日（2012-06-15）\n\n"
            "提案一（案號：101-01）\n"
            "案由：有關建築技術規則建築設計施工編第85條及第89條防火區劃貫穿部耐火填塞材料認定基準疑義案。\n"
            "說明：\n"
            "一、按建築技術規則建築設計施工編第85條規定，貫穿防火區劃牆壁或樓地板之風管及管線，應於貫穿部位施作防火填塞。\n"
            "二、實務抽查常見金屬給水管僅以一般水泥砂漿填縫而未檢附試驗報告，各縣市查核標準不一，爰提請統一認定。\n"
            "決議：\n"
            "一、凡貫穿一小時以上防火時效牆壁或樓地板之設備管線，一律應採用經中央主管建築機關審核認可之防火填塞材料施作。\n"
            "二、若屬公稱管徑50毫米以下之單一金屬管，且貫穿孔隙以無收縮水泥砂漿密實填塞厚度達10公分以上者，得免另檢附個別工法同型式試驗報告。\n"
            "三、塑膠類管線（PVC、ABS）不論管徑大小，均不得適用前項免檢附試驗報告之簡化規定。"
        ),
        font_file,
        fontsize=11.5,
    )

    p3 = doc1.new_page(width=595, height=842)
    _draw_text_block(
        p3,
        fitz.Rect(55, 55, 540, 780),
        (
            "提案二（案號：101-02）\n"
            "案由：有關建築技術規則建築設計施工編第99條屋頂避難平臺面積檢討扣除機電設備空間認定案。\n"
            "說明：\n"
            "一、五層以上供公眾使用建築物應設置屋頂避難平臺，其面積不得小於該棟建築面積二分之一。\n"
            "二、屋頂層常設有冷卻水塔及空調主機，是否得計入有效避難面積存有爭議。\n"
            "決議：\n"
            "一、屋頂避難平臺範圍內不得設置固定式冷卻水塔、空調主機或太陽能支架基座等阻礙人員聚集之設施。\n"
            "二、通往屋頂避難平臺之安全梯出入口前方，應留設淨寬度1.5公尺以上之順暢避難通道。"
        ),
        font_file,
        fontsize=11.5,
    )
    _rasterize_as_scanned_pdf(doc1, pdf1_path)
    doc1.close()
    created.append(pdf1_path)

    # =========================================================================
    # PDF 2: 2019-09-20 (含前置公文函 + 跨頁提案 P.2-P.3 + 複雜表格與工程剖面圖)
    # =========================================================================
    pdf2_path = output_dir / "2019-09-20_第54次建築技術與防火避難一致性會議紀錄.pdf"
    doc2 = fitz.open()
    _draw_official_letter_page(
        doc2,
        font_file,
        doc_no="營署建管字第1081192045號",
        date_roc="108年9月20日",
        subject="第54次建築技術與防火避難一致性會議",
    )

    d2_p2 = doc2.new_page(width=595, height=842)
    _draw_text_block(
        d2_p2,
        fitz.Rect(55, 55, 540, 780),
        (
            "第54次建築技術與防火避難一致性會議紀錄\n"
            "開會日期：中華民國108年9月20日（2019-09-20）\n\n"
            "提案一（案號：108-04）\n"
            "案由：修正「建築技術規則建築設計施工編第85條及第89條防火區劃貫穿部耐火填塞」配合CNS 15814標準實施後之阻火性能認定案。\n"
            "說明：\n"
            "一、查本署101年6月15日第18次一致性會議提案一（案號：101-01）原允許管徑50毫米以下單一金屬管以水泥砂漿填塞免附試驗報告。\n"
            "二、惟近年國家標準CNS 15814「建築構件貫穿部防火封堵系統耐火試驗法」已明定遮焰性（F）與阻熱性（T）雙重指標，單純水泥砂漿因熱傳導可能導致背火面引燃，爰重新檢討適用基準。"
        ),
        font_file,
        fontsize=11.5,
    )

    d2_p3 = doc2.new_page(width=595, height=842)
    _draw_text_block(
        d2_p3,
        fitz.Rect(55, 55, 540, 360),
        (
            "（續上頁 提案一 案號：108-04）\n"
            "決議：\n"
            "一、自中華民國109年1月1日起掛件申請建造執照之案件，廢止第18次會議提案一第二點有關「50毫米以下金屬管以無收縮水泥砂漿填塞免附試驗報告」之放寬規定。\n"
            "二、所有貫穿防火區劃牆體或樓地板之金屬管、塑膠管及匯流排槽，均應檢附符合CNS 15814試驗標準之認可通知書，並依附表一及附圖一之孔徑與阻火膨脹倍率規範施作。\n"
            "三、既有合法建築物辦理室內裝修而未變更原防火區劃主幹管線者，得維持原核准標準，免追溯適用本決議。"
        ),
        font_file,
        fontsize=11.5,
    )
    _draw_complex_table_and_diagram(
        d2_p3,
        top_y=375,
        font_file=font_file,
        caption="附表一暨附圖一：CNS 15814 各類管線貫穿部防火封堵性能基準對照表與剖面圖",
    )
    doc2.save(str(pdf2_path))
    doc2.close()
    created.append(pdf2_path)

    # =========================================================================
    # PDF 3: 2024-11-08 (無前置函文直接進議程 + 2024最新演變增訂光電管線 + 地下室電動車充電樁附圖案)
    # =========================================================================
    pdf3_path = output_dir / "2024-11-08_第82次建築技術與防火避難一致性會議紀錄.pdf"
    doc3 = fitz.open()

    d3_p1 = doc3.new_page(width=595, height=842)
    _draw_text_block(
        d3_p1,
        fitz.Rect(55, 55, 540, 780),
        (
            "第82次建築技術與防火避難一致性會議紀錄\n"
            "開會日期：中華民國113年11月8日（2024-11-08）\n\n"
            "提案一（案號：113-07）\n"
            "案由：增訂屋頂太陽能光電直流電纜與光纖管槽貫穿防火區劃樓地板之耐火填塞及標示一致性規範案（續修第54次會議案號108-04）。\n"
            "說明：\n"
            "一、配合建築物設置太陽光電發電設備標準上路，屋頂光電直流電纜垂直貫穿各層管道間樓地板案例激增。\n"
            "二、直流高壓電纜外被覆受熱特性與傳統給水金屬管不同，第54次會議決議尚未明定線束占積率上限與現場識別標章。\n"
            "決議：\n"
            "一、維持第54次會議（案號：108-04）全面依CNS 15814檢附耐火封堵認可通知書之原則，並增訂太陽光電直流電纜與通訊光纖束貫穿孔內部電纜截面積占積率不得超過貫穿開孔面積百分之四十（40%）。\n"
            "二、每一貫穿封堵完成面旁30公分範圍內，應張貼防水耐候型「防火填塞施工資訊銘牌」（載明認可字號、施作廠商、完工日期及檢修編號），始得核發使用執照。\n"
            "三、本決議自即日（113年11月8日）起生效實施。"
        ),
        font_file,
        fontsize=11.5,
    )

    d3_p2 = doc3.new_page(width=595, height=842)
    _draw_text_block(
        d3_p2,
        fitz.Rect(55, 55, 540, 390),
        (
            "提案二（案號：113-08）\n"
            "案由：有關公寓大廈地下室停車空間增設電動汽車充電設備（EVSE）之防火區劃分隔與配電管槽防護認定案。\n"
            "說明：\n"
            "一、既有及新建建築物地下層集中設置電動車充電車位時，各地方建管與消防單位對專用配電盤室區劃標準見解不一。\n"
            "二、提請統一充電專用幹線與防火捲門連動界面之查核原則。\n"
            "決議：\n"
            "一、地下每層電動車充電設備總裝設容量達100瓩（kW）以上者，其充電專用主配電盤應設於具一小時以上防火時效牆壁及防火門區劃之專用電氣室，並嚴禁設於安全梯間下方。\n"
            "二、充電專用電纜橋架跨越不同防火區劃時，應設置緊急斷電連動接點並依附圖二施作雙側耐火封堵。"
        ),
        font_file,
        fontsize=11.5,
    )
    _draw_complex_table_and_diagram(
        d3_p2,
        top_y=405,
        font_file=font_file,
        caption="附圖二暨對照表：地下室電動車充電幹線跨越防火區劃耐火封堵配置圖",
    )

    doc3.save(str(pdf3_path))
    doc3.close()
    created.append(pdf3_path)

    for p in created:
        logger.info("已產生測試用會議紀錄 PDF: %s", p)
    return created


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    settings = Settings.from_env()
    create_all_test_pdfs(settings.pdf_source_dir)
