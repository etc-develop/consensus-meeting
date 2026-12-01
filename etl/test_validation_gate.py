from __future__ import annotations

from proposal_parser import ExtractedProposal, validate_proposals
from vlm_extractor import VlmPageResult


def run_validation_gate_checks() -> None:
    sample_pages = [
        VlmPageResult(
            page_number=2,
            page_type="agenda_content",
            has_media=False,
            verbatim_text="宣導事項：\n一、第六組：RoHS 標示應使用繁體中文。\n\n提案一\n案由：測試案一\n決議：照案通過。",
        ),
        VlmPageResult(
            page_number=3,
            page_type="agenda_content",
            has_media=True,
            verbatim_text="提案二\n案由：測試案二\n決議：修正通過。[附圖/附表]",
        ),
    ]

    # Case 1: 總數為 0 -> NEEDS_REVIEW
    ok_zero, reasons_zero = validate_proposals([], sample_pages, total_pages=3)
    assert not ok_zero and any("0" in r for r in reasons_zero)

    # Case 2: 討論議題決議為空 -> NEEDS_REVIEW
    ok_empty, reasons_empty = validate_proposals(
        [
            ExtractedProposal(
                item_type="proposal",
                proposal_code="1",
                topic="測試案一",
                description="",
                resolution="   ",
                start_page=2,
                end_page=3,
                has_media=True,
            )
        ],
        sample_pages,
        total_pages=3,
    )
    assert not ok_empty and any("resolution" in r for r in reasons_empty)

    # Case 3: 宣導事項內容 (description) 為空 -> NEEDS_REVIEW
    ok_ann_empty, reasons_ann_empty = validate_proposals(
        [
            ExtractedProposal(
                item_type="announcement",
                proposal_code="宣導事項一",
                topic="RoHS 宣導",
                description="   ",
                resolution="",
                start_page=2,
                end_page=3,
                has_media=False,
            )
        ],
        sample_pages,
        total_pages=3,
    )
    assert not ok_ann_empty and any("description" in r for r in reasons_ann_empty)

    # Case 4: 頁碼跳號斷層 (漏失第 3 頁議題) -> NEEDS_REVIEW
    ok_gap, reasons_gap = validate_proposals(
        [
            ExtractedProposal(
                item_type="announcement",
                proposal_code="宣導事項一",
                topic="RoHS 標示應使用繁體中文",
                description="一、第六組：RoHS 標示應使用繁體中文。",
                resolution="",
                start_page=2,
                end_page=2,
                has_media=False,
            ),
            ExtractedProposal(
                item_type="proposal",
                proposal_code="1",
                topic="測試案一",
                description="",
                resolution="照案通過。",
                start_page=2,
                end_page=2,
                has_media=False,
            ),
        ],
        sample_pages,
        total_pages=3,
    )
    assert not ok_gap and any("跳號斷層" in r for r in reasons_gap)

    # Case 5: 同時包含宣導事項與討論議題之完整合法紀錄 -> PUBLISHED (is_valid = True)
    ok_valid, reasons_valid = validate_proposals(
        [
            ExtractedProposal(
                item_type="announcement",
                proposal_code="宣導事項一",
                topic="RoHS 標示應使用繁體中文",
                description="一、第六組：RoHS 標示應使用繁體中文。",
                resolution="",
                start_page=2,
                end_page=2,
                has_media=False,
            ),
            ExtractedProposal(
                item_type="proposal",
                proposal_code="1",
                topic="測試案一",
                description="",
                resolution="照案通過。",
                start_page=2,
                end_page=2,
                has_media=False,
            ),
            ExtractedProposal(
                item_type="proposal",
                proposal_code="2",
                topic="測試案二",
                description="",
                resolution="修正通過。",
                start_page=3,
                end_page=3,
                has_media=True,
            ),
        ],
        sample_pages,
        total_pages=3,
    )
    assert ok_valid and not reasons_valid
    print("ALL DUAL-TRACK VALIDATION GATE CHECKS PASSED!")


if __name__ == "__main__":
    run_validation_gate_checks()
