use std::collections::{HashMap, HashSet};
use std::convert::Infallible;

use axum::response::sse::Event;
use futures_util::StreamExt;
use serde::{Deserialize, Serialize};
use tokio::sync::mpsc;
use tokio_stream::wrappers::ReceiverStream;

use crate::config::AppConfig;
use crate::models::{
    ChatMessageInput, ReferenceMetadata, ReferencesSplitPayload, RetrievedProposal,
};

const MAX_SINGLE_ITEM_BODY_CHARS: usize = 1600;
const MAX_TOTAL_CONTEXT_CHARS: usize = 13500;
const MAX_HISTORY_MSG_CHARS: usize = 1200;

const STRICT_SYSTEM_PROMPT: &str = r#"你是一位專業、親切且嚴謹的「一致性會議紀錄查詢與檢驗規範對話顧問」（同時涵蓋「討論議題決議」與「宣導事項」）。
請嚴格遵守以下規範與使用者進行單輪或多輪對話：

1. **零幻覺與原文忠實原則**：
   - 所有法規規範、檢驗標準與會議結論皆僅能依據下方提供的【歷史會議紀錄檢索資料】及前文已引用的會議紀錄回答，嚴禁憑空臆測或竄改決議條件與標準字號。
   - 若使用者詢問公式試算（例如代入特定標稱電壓計算施打電壓），可依據檢索資料中的明確公式逐步代入計算並說明結果。
   - 若檢索資料與對話上文皆完全沒有與問題相關的紀錄，**請只回覆單一句話**：「目前資料庫已上架的一致性會議紀錄中，查無與此問題直接相關的討論議題或宣導事項紀錄。」嚴禁順帶列舉不相關文件，且**絕對不可出現任何 `[REF:數字]` 標記**。

2. **智慧切換「歷年時間軸梳理」與「自然上下文對話」**：
   - 當使用者提出**全新主題或詢問歷年演變**時，請依會議日期「由舊到新」按時間軸梳理，並標明各筆屬於「**討論議題決議**」或「**宣導事項**」及前後差異。
   - 當使用者正在進行**上下文追問**（例如：「那年費怎麼算？」、「如果超過期限怎麼辦？」、「幫我比較前兩點差異」、「代入 380V 算看看」），請**像專業顧問聊天般直接承接上文脈絡、針對追問重點自然且完整地解答**，無須把上一輪已講過的整套時間軸重新背誦一遍。

3. **強制精準引用標記 `[REF:項目ID]`**：
   - 每一項引述之結論、宣導要點或關鍵規範後方，**必須附上實際引用的 `[REF:數字]` 標記**（例如：`...正負向負載應達 5400Pa 以上 [REF:50]。`）；未實際引用的資料絕對不可標註。
   - 同一段落針對同一來源請只標註一次 `[REF:數字]`；若同時引用不同頁碼之多筆請分開寫為 `[REF:49] [REF:50]`。
   - 若引用的項目註明「含附圖/附表：是」，請主動提醒使用者可點擊該 `[REF:數字]` 按鈕開啟右側原始 PDF 核對完整圖表。

4. **數學與電氣公式符號規範**：
   - 遇到上下標、希臘字母或計算公式（例如 $U_{\mathrm{n}} + 1200$、$(U_{\mathrm{n}} + 1200) \times 1.414$、$\Delta$、$I_{\mathrm{sc}}$），**請統一使用標準行內 `$...$` 或獨立行 `$$...$$` LaTeX 語法包覆**，切勿輸出未加 `$` 包覆之裸露 LaTeX 指令。"#;

const QUERY_REWRITE_SYSTEM_PROMPT: &str = r#"你是一個檢索查詢改寫器。請根據「對話歷史」將使用者的「最新提問」補齊省略的主詞、產品名稱、標準編號（如 CNS/IEC）與核心技術關鍵字，改寫為一句完整、獨立的繁體中文檢索關鍵句。
規則：
1. 若最新提問已經包含明確產品與主題，保留原意並補充關鍵字即可。
2. 若最新提問含有代名詞或省略主詞（如「那年費呢？」、「後來有改嗎？」、「直流側怎麼算？」），務必將前文討論的商品或標準名稱補入句中。
3. 只輸出改寫後的單行檢索句（80 字以內），嚴禁回答問題，嚴禁附加任何解釋或標點前綴。"#;

#[derive(Serialize, Clone)]
struct OllamaChatMessage {
    role: String,
    content: String,
}

#[derive(Serialize)]
struct OllamaChatOptions {
    temperature: f32,
    num_ctx: u32,
    num_predict: i32,
}

#[derive(Serialize)]
struct OllamaChatRequest<'a> {
    model: &'a str,
    stream: bool,
    think: bool,
    keep_alive: &'a str,
    options: OllamaChatOptions,
    messages: Vec<OllamaChatMessage>,
}

#[derive(Deserialize)]
struct OllamaNonStreamResponse {
    message: Option<OllamaStreamMessage>,
}

#[derive(Deserialize)]
struct OllamaStreamChunk {
    message: Option<OllamaStreamMessage>,
    done_reason: Option<String>,
}

#[derive(Deserialize)]
struct OllamaStreamMessage {
    content: Option<String>,
}

#[derive(Serialize)]
struct TokenPayload {
    content: String,
}

#[derive(Serialize)]
struct ErrorPayload {
    error: String,
}

/// 代表同一份會議檔案、完全相同頁碼區間 `(meeting_id, start_page, end_page)` 合併後的檢索單位
pub struct MergedRetrievalGroup {
    pub metadata: ReferenceMetadata,
    pub items: Vec<RetrievedProposal>,
}

fn truncate_chars_with_suffix(text: &str, max_chars: usize, suffix: &str) -> String {
    if text.chars().count() <= max_chars {
        return text.to_string();
    }
    let truncated: String = text.chars().take(max_chars).collect();
    format!("{}{}", truncated, suffix)
}

/// 從最近幾輪對話歷史的 Assistant 回答中提取曾實際引用過的 `[REF:id]`，供追問時保底帶入上下文
pub fn extract_recent_history_ref_ids(history: &[ChatMessageInput]) -> Vec<i32> {
    let mut ordered_ids: Vec<i32> = Vec::new();
    let mut seen: HashSet<i32> = HashSet::new();

    for msg in history
        .iter()
        .rev()
        .filter(|m| m.role == "assistant")
        .take(2)
    {
        for id in extract_cited_ref_ids(&msg.content) {
            if seen.insert(id) {
                ordered_ids.push(id);
            }
        }
    }
    ordered_ids.truncate(6);
    ordered_ids
}

/// 多輪對話檢索詞改寫：當存在歷史訊息時，自動結合上下文補齊省略的主詞/商品名稱以利精準檢索
pub async fn rewrite_followup_query(
    http_client: &reqwest::Client,
    config: &AppConfig,
    user_query: &str,
    history: &[ChatMessageInput],
) -> String {
    let valid_history: Vec<&ChatMessageInput> = history
        .iter()
        .filter(|m| (m.role == "user" || m.role == "assistant") && !m.content.trim().is_empty())
        .collect();

    if valid_history.is_empty() {
        return user_query.to_string();
    }

    let mut conv_digest = String::new();
    for msg in valid_history.iter().rev().take(4).rev() {
        let role_label = if msg.role == "user" { "使用者" } else { "顧問回答摘要" };
        let snippet = truncate_chars_with_suffix(msg.content.trim(), 320, "…");
        conv_digest.push_str(&format!("{}：{}\n", role_label, snippet));
    }

    let req_body = OllamaChatRequest {
        model: &config.ollama_chat_llm_model,
        stream: false,
        think: false,
        keep_alive: &config.ollama_chat_keep_alive,
        options: OllamaChatOptions {
            temperature: 0.0,
            num_ctx: 4096,
            num_predict: 120,
        },
        messages: vec![
            OllamaChatMessage {
                role: "system".to_string(),
                content: QUERY_REWRITE_SYSTEM_PROMPT.to_string(),
            },
            OllamaChatMessage {
                role: "user".to_string(),
                content: format!(
                    "【對話歷史】：\n{digest}\n【最新提問】：\n{query}\n\n請輸出改寫後的獨立檢索句：",
                    digest = conv_digest,
                    query = user_query
                ),
            },
        ],
    };

    let url = format!("{}/api/chat", config.ollama_base_url);
    if let Ok(resp) = http_client.post(&url).json(&req_body).send().await {
        if let Ok(ok_resp) = resp.error_for_status() {
            if let Ok(parsed) = ok_resp.json::<OllamaNonStreamResponse>().await {
                if let Some(raw_rewritten) = parsed.message.and_then(|m| m.content) {
                    let cleaned = strip_think_tags(&raw_rewritten)
                        .lines()
                        .next()
                        .unwrap_or("")
                        .trim()
                        .trim_matches('"')
                        .trim_matches('「')
                        .trim_matches('」')
                        .to_string();
                    if cleaned.chars().count() >= 4 {
                        tracing::info!(
                            original = %user_query,
                            rewritten = %cleaned,
                            "完成多輪對話檢索詞改寫"
                        );
                        return cleaned;
                    }
                }
            }
        }
    }

    // Fallback：串接上一輪使用者提問與本輪追問
    if let Some(prev_user) = valid_history.iter().rev().find(|m| m.role == "user") {
        let prev_short = truncate_chars_with_suffix(prev_user.content.trim(), 80, "");
        return format!("{} {}", prev_short, user_query);
    }
    user_query.to_string()
}

fn strip_think_tags(s: &str) -> String {
    let mut out = s.to_string();
    while let Some(start) = out.find("<think>") {
        if let Some(end_rel) = out[start..].find("</think>") {
            let end = start + end_rel + "</think>".len();
            out.replace_range(start..end, "");
        } else {
            out.truncate(start);
            break;
        }
    }
    out
}

pub fn group_proposals_by_file_and_page(
    proposals: &[RetrievedProposal],
) -> Vec<MergedRetrievalGroup> {
    let mut groups: Vec<MergedRetrievalGroup> = Vec::new();
    let mut key_to_idx: HashMap<(i32, i32, i32), usize> = HashMap::new();

    for p in proposals {
        let key = (p.meeting_id, p.start_page, p.end_page);
        if let Some(&idx) = key_to_idx.get(&key) {
            let grp = &mut groups[idx];
            grp.items.push(p.clone());
            grp.metadata.has_media = grp.metadata.has_media || p.has_media;

            let has_prop = grp.items.iter().any(|it| it.item_type == "proposal");
            let has_ann = grp.items.iter().any(|it| it.item_type == "announcement");
            grp.metadata.item_type = if has_prop && has_ann {
                "mixed".to_string()
            } else if has_ann {
                "announcement".to_string()
            } else {
                "proposal".to_string()
            };

            let combined_topics: Vec<String> = grp
                .items
                .iter()
                .map(|it| it.topic.trim().to_string())
                .filter(|s| !s.is_empty())
                .collect();
            grp.metadata.topic = format!("同頁共 {} 項：{}", grp.items.len(), combined_topics.join(" ／ "));

            let combined_codes: Vec<String> = grp
                .items
                .iter()
                .filter_map(|it| it.proposal_code.as_ref().map(|c| c.trim().to_string()))
                .filter(|s| !s.is_empty())
                .collect();
            grp.metadata.proposal_code = if combined_codes.is_empty() {
                None
            } else {
                Some(combined_codes.join("、"))
            };
        } else {
            let idx = groups.len();
            key_to_idx.insert(key, idx);
            groups.push(MergedRetrievalGroup {
                metadata: ReferenceMetadata::from(p),
                items: vec![p.clone()],
            });
        }
    }

    groups
}

fn format_single_item_detail(p: &RetrievedProposal) -> String {
    let pdf_hint = "…（後續完整條文請點選引用檢視右側原始 PDF）";
    if p.item_type == "announcement" {
        let code_str = p.proposal_code.as_deref().unwrap_or("宣導事項");
        let raw_body = p
            .description
            .as_deref()
            .filter(|s| !s.trim().is_empty())
            .unwrap_or_else(|| p.resolution.as_str());
        let body = truncate_chars_with_suffix(raw_body, MAX_SINGLE_ITEM_BODY_CHARS, pdf_hint);
        format!(
            "項目類型：宣導事項\n\
             宣導編號/單位：{code}\n\
             宣導主題：\n{topic}\n\
             宣導內容原文：\n{body}",
            code = code_str,
            topic = p.topic,
            body = body
        )
    } else {
        let code_str = p.proposal_code.as_deref().unwrap_or("無明確案號");
        let raw_desc = p
            .description
            .as_deref()
            .filter(|s| !s.trim().is_empty())
            .unwrap_or("（無獨立說明段）");
        let desc_str = truncate_chars_with_suffix(raw_desc, 900, pdf_hint);
        let res_str =
            truncate_chars_with_suffix(&p.resolution, MAX_SINGLE_ITEM_BODY_CHARS, pdf_hint);
        format!(
            "項目類型：討論議題\n\
             提案案號：{code}\n\
             案由原文：\n{topic}\n\
             說明原文：\n{desc}\n\
             決議原文：\n{res}",
            code = code_str,
            topic = p.topic,
            desc = desc_str,
            res = res_str
        )
    }
}

fn build_grouped_context(groups: &[MergedRetrievalGroup]) -> String {
    if groups.is_empty() {
        return "【歷史會議紀錄檢索資料】：（查無符合條件之討論議題或宣導事項紀錄）".to_string();
    }

    let mut buf =
        String::from("【歷史會議紀錄檢索資料（含討論議題與宣導事項，已依時間由舊到新排序）】：\n\n");
    let mut current_chars = buf.chars().count();

    for grp in groups {
        let meta = &grp.metadata;
        let date_str = meta
            .meeting_date
            .map(|d| d.format("%Y-%m-%d").to_string())
            .unwrap_or_else(|| "日期未載明".to_string());
        let media_str = if meta.has_media {
            "是（內含複雜附表或附圖，請檢視原件）"
        } else {
            "否"
        };

        let mut block = format!(
            "====================================\n\
             引用標記：[REF:{id}]\n\
             會議日期：{date}\n\
             會議名稱：{title}\n\
             原始頁碼：P.{start}-P.{end}\n\
             含附圖/附表：{media}\n",
            id = meta.id,
            date = date_str,
            title = meta.meeting_title,
            start = meta.start_page,
            end = meta.end_page,
            media = media_str,
        );

        if grp.items.len() == 1 {
            block.push_str(&format_single_item_detail(&grp.items[0]));
            block.push_str("\n\n");
        } else {
            block.push_str(&format!(
                "（本頁共收錄 {} 項紀錄，引用任一項皆請統一標註 [REF:{}]）：\n",
                grp.items.len(),
                meta.id
            ));
            for (sub_idx, item) in grp.items.iter().enumerate() {
                block.push_str(&format!(
                    "--- 同頁第 {} 項 ---\n{}\n",
                    sub_idx + 1,
                    format_single_item_detail(item)
                ));
            }
            block.push('\n');
        }

        let block_chars = block.chars().count();
        if current_chars + block_chars > MAX_TOTAL_CONTEXT_CHARS && current_chars > 1500 {
            let summary_only = format!(
                "====================================\n\
                 引用標記：[REF:{id}]｜{date}｜{title} (P.{start}-P.{end})｜主題：{topic}\n\n",
                id = meta.id,
                date = date_str,
                title = meta.meeting_title,
                start = meta.start_page,
                end = meta.end_page,
                topic = truncate_chars_with_suffix(&meta.topic, 140, "…")
            );
            current_chars += summary_only.chars().count();
            buf.push_str(&summary_only);
        } else {
            current_chars += block_chars;
            buf.push_str(&block);
        }
    }
    buf
}

pub fn extract_cited_ref_ids(answer_text: &str) -> HashSet<i32> {
    let mut ids = HashSet::new();
    let upper = answer_text.to_ascii_uppercase();
    let mut search_from = 0;

    while let Some(rel_idx) = upper[search_from..].find("[REF:") {
        let content_start = search_from + rel_idx + "[REF:".len();
        if let Some(end_rel) = upper[content_start..].find(']') {
            let inside = &answer_text[content_start..content_start + end_rel];
            let mut num_buf = String::new();
            for ch in inside.chars() {
                if ch.is_ascii_digit() {
                    num_buf.push(ch);
                } else if !num_buf.is_empty() {
                    if let Ok(id) = num_buf.parse::<i32>() {
                        ids.insert(id);
                    }
                    num_buf.clear();
                }
            }
            if !num_buf.is_empty() {
                if let Ok(id) = num_buf.parse::<i32>() {
                    ids.insert(id);
                }
            }
            search_from = content_start + end_rel + 1;
        } else {
            break;
        }
    }

    ids
}

fn is_pure_no_relevant_record_answer(answer_text: &str) -> bool {
    // 僅在整篇回答屬於簡短拒答說明時才清空引用，避免長篇正面解答末尾補充「某細節查無紀錄」時誤刪前文有效引用
    if answer_text.chars().count() > 220 {
        return false;
    }
    let no_hit_phrases = [
        "查無與此問題",
        "查無與本問題",
        "查無相關",
        "並未包含任何",
        "未包含任何",
        "完全沒有提及",
        "並未提及",
        "並不存在於這些文件",
        "無法依據您提供的資料梳理",
        "無任何與此問題相關",
    ];
    no_hit_phrases.iter().any(|kw| answer_text.contains(kw))
}

pub fn partition_references(
    all_refs: &[ReferenceMetadata],
    answer_text: &str,
) -> ReferencesSplitPayload {
    if is_pure_no_relevant_record_answer(answer_text) {
        return ReferencesSplitPayload {
            cited: Vec::new(),
            uncited: all_refs.to_vec(),
        };
    }

    let cited_ids = extract_cited_ref_ids(answer_text);
    let mut cited = Vec::new();
    let mut uncited = Vec::new();

    for item in all_refs {
        if cited_ids.contains(&item.id) {
            cited.push(item.clone());
        } else {
            uncited.push(item.clone());
        }
    }

    ReferencesSplitPayload { cited, uncited }
}

/// 執行單輪 Ollama 串流並轉發 token 事件，回傳 `(本輪累積文字, 是否因達長度上限截斷, 通道是否仍開啟)`
async fn run_single_ollama_stream(
    http_client: &reqwest::Client,
    url: &str,
    req_body: &OllamaChatRequest<'_>,
    tx: &mpsc::Sender<Result<Event, Infallible>>,
) -> Result<(String, bool, bool), String> {
    let resp = http_client
        .post(url)
        .json(req_body)
        .send()
        .await
        .map_err(|e| format!("無法連線至本地 Ollama 服務: {}", e))?
        .error_for_status()
        .map_err(|e| format!("本地模型推論失敗: {}", e))?;

    let mut byte_stream = resp.bytes_stream();
    let mut raw_bytes_buf: Vec<u8> = Vec::new();
    let mut inside_think = false;
    let mut round_text = String::new();
    let mut hit_length_limit = false;

    let mut process_json_line = |raw_line: &str| -> Option<String> {
        let trimmed = raw_line.trim();
        if trimmed.is_empty() {
            return None;
        }
        let parsed = serde_json::from_str::<OllamaStreamChunk>(trimmed).ok()?;
        if parsed.done_reason.as_deref() == Some("length") {
            hit_length_limit = true;
        }
        let mut out_tok = String::new();
        if let Some(msg) = parsed.message {
            if let Some(mut token) = msg.content {
                if token.contains("<think>") {
                    inside_think = true;
                    if let Some(pos) = token.find("<think>") {
                        token = token[..pos].to_string();
                    }
                }
                if inside_think {
                    if let Some(end_pos) = token.find("</think>") {
                        inside_think = false;
                        token = token[end_pos + "</think>".len()..].to_string();
                    } else {
                        return None;
                    }
                }
                if !token.is_empty() {
                    out_tok = token;
                }
            }
        }
        if out_tok.is_empty() {
            None
        } else {
            Some(out_tok)
        }
    };

    while let Some(chunk_res) = byte_stream.next().await {
        let bytes = match chunk_res {
            Ok(b) => b,
            Err(err) => {
                tracing::error!(error = %err, "讀取 Ollama 串流中斷");
                break;
            }
        };

        raw_bytes_buf.extend_from_slice(&bytes);

        // 以完整換行位元組 `\n` 為界切分，100% 避免中文字 UTF-8 跨封包截斷亂碼
        while let Some(newline_pos) = raw_bytes_buf.iter().position(|&b| b == b'\n') {
            let line_bytes: Vec<u8> = raw_bytes_buf.drain(..=newline_pos).collect();
            let raw_line = String::from_utf8_lossy(&line_bytes);
            if let Some(tok) = process_json_line(&raw_line) {
                round_text.push_str(&tok);
                if let Ok(json_str) = serde_json::to_string(&TokenPayload { content: tok }) {
                    if tx
                        .send(Ok(Event::default().event("token").data(json_str)))
                        .await
                        .is_err()
                    {
                        return Ok((round_text, hit_length_limit, false));
                    }
                }
            }
        }
    }

    // 沖刷串流結束時可能未帶 `\n` 的最後一行
    if !raw_bytes_buf.is_empty() {
        let tail_line = String::from_utf8_lossy(&raw_bytes_buf);
        if let Some(tok) = process_json_line(&tail_line) {
            round_text.push_str(&tok);
            if let Ok(json_str) = serde_json::to_string(&TokenPayload { content: tok }) {
                if tx
                    .send(Ok(Event::default().event("token").data(json_str)))
                    .await
                    .is_err()
                {
                    return Ok((round_text, hit_length_limit, false));
                }
            }
        }
    }

    Ok((round_text, hit_length_limit, true))
}

pub fn stream_chat_response(
    http_client: reqwest::Client,
    config: AppConfig,
    user_query: String,
    history: Vec<ChatMessageInput>,
    proposals: Vec<RetrievedProposal>,
) -> ReceiverStream<Result<Event, Infallible>> {
    let (tx, rx) = mpsc::channel::<Result<Event, Infallible>>(64);

    tokio::spawn(async move {
        let merged_groups = group_proposals_by_file_and_page(&proposals);
        let all_refs: Vec<ReferenceMetadata> =
            merged_groups.iter().map(|g| g.metadata.clone()).collect();

        if let Ok(candidates_json) = serde_json::to_string(&all_refs) {
            if tx
                .send(Ok(Event::default().event("candidates").data(candidates_json)))
                .await
                .is_err()
            {
                return;
            }
        }

        let context_block = build_grouped_context(&merged_groups);

        let filtered_history: Vec<ChatMessageInput> = history
            .into_iter()
            .filter(|m| (m.role == "user" || m.role == "assistant") && !m.content.trim().is_empty())
            .collect();
        let has_history = !filtered_history.is_empty();

        let mut messages: Vec<OllamaChatMessage> = Vec::with_capacity(filtered_history.len() + 4);
        messages.push(OllamaChatMessage {
            role: "system".to_string(),
            content: STRICT_SYSTEM_PROMPT.to_string(),
        });

        for msg in filtered_history.into_iter().rev().take(6).rev() {
            let trimmed_content =
                truncate_chars_with_suffix(msg.content.trim(), MAX_HISTORY_MSG_CHARS, "…");
            messages.push(OllamaChatMessage {
                role: msg.role,
                content: trimmed_content,
            });
        }

        let user_instruction = if has_history {
            format!(
                "{context}\n\n【使用者延續對話追問】：\n{query}\n\n請結合上方檢索資料與前文對話脈絡，自然、直接且完整地回答此追問；引用規範依據時請附上對應的 [REF:項目ID]，公式請以 $...$ 包覆（若與檢索資料及前文完全無關，請只回覆：「目前資料庫已上架的一致性會議紀錄中，查無與此問題直接相關的討論議題或宣導事項紀錄。」且不附任何 [REF:數字]）：",
                context = context_block,
                query = user_query
            )
        } else {
            format!(
                "{context}\n\n【使用者提問】：\n{query}\n\n請依時間先後順序梳理與提問直接相關之『討論議題決議』與『宣導事項』內容或演變，正面引用時附上對應的 [REF:項目ID]，公式請以 $...$ 包覆（注意：若上方檢索資料皆與提問主題無關，請只輸出單一句話：「目前資料庫已上架的一致性會議紀錄中，查無與此問題直接相關的討論議題或宣導事項紀錄。」嚴禁列舉不相關文件或輸出任何 [REF:數字]）：",
                context = context_block,
                query = user_query
            )
        };

        messages.push(OllamaChatMessage {
            role: "user".to_string(),
            content: user_instruction,
        });

        let url = format!("{}/api/chat", config.ollama_base_url);
        let effective_num_ctx = config.ollama_num_ctx.max(16384);
        let effective_num_predict = config.ollama_num_predict.max(4096);

        let req_body = OllamaChatRequest {
            model: &config.ollama_chat_llm_model,
            stream: true,
            think: config.ollama_think,
            keep_alive: &config.ollama_chat_keep_alive,
            options: OllamaChatOptions {
                temperature: 0.15,
                num_ctx: effective_num_ctx,
                num_predict: effective_num_predict,
            },
            messages: messages.clone(),
        };

        let (mut full_answer, hit_length_limit, client_alive) =
            match run_single_ollama_stream(&http_client, &url, &req_body, &tx).await {
                Ok(res) => res,
                Err(err_msg) => {
                    tracing::error!(error = %err_msg, "呼叫 Ollama 串流失敗");
                    let payload = serde_json::to_string(&ErrorPayload { error: err_msg })
                        .unwrap_or_else(|_| "{\"error\":\"推論失敗\"}".to_string());
                    let _ = tx.send(Ok(Event::default().event("error").data(payload))).await;
                    return;
                }
            };

        if !client_alive {
            return;
        }

        // 若回答極長觸發單輪輸出長度上限 (done_reason == "length")，自動無縫續寫補完未完段落
        if hit_length_limit && !full_answer.trim().is_empty() {
            tracing::warn!(
                generated_chars = full_answer.chars().count(),
                "偵測到單輪生成觸發 done_reason=length，啟動無縫自動續寫..."
            );
            messages.push(OllamaChatMessage {
                role: "assistant".to_string(),
                content: full_answer.clone(),
            });
            messages.push(OllamaChatMessage {
                role: "user".to_string(),
                content: "請緊接著上文最後一個字繼續把尚未寫完的句子與剩餘重點完整收尾（切勿重複前文已經寫過的內容，並繼續保持 [REF:數字] 引用標記）：".to_string(),
            });

            let cont_req = OllamaChatRequest {
                model: &config.ollama_chat_llm_model,
                stream: true,
                think: config.ollama_think,
                keep_alive: &config.ollama_chat_keep_alive,
                options: OllamaChatOptions {
                    temperature: 0.15,
                    num_ctx: effective_num_ctx,
                    num_predict: 2048,
                },
                messages,
            };

            if let Ok((cont_text, _, still_alive)) =
                run_single_ollama_stream(&http_client, &url, &cont_req, &tx).await
            {
                full_answer.push_str(&cont_text);
                if !still_alive {
                    return;
                }
            }
        }

        let split_payload = partition_references(&all_refs, &full_answer);
        tracing::info!(
            merged_candidates = all_refs.len(),
            cited_count = split_payload.cited.len(),
            uncited_count = split_payload.uncited.len(),
            total_answer_chars = full_answer.chars().count(),
            "完成同頁合併與回答引用解析分流"
        );
        if let Ok(refs_json) = serde_json::to_string(&split_payload) {
            let _ = tx
                .send(Ok(Event::default().event("references").data(refs_json)))
                .await;
        }

        let _ = tx
            .send(Ok(Event::default()
                .event("done")
                .data("{\"status\":\"completed\"}")))
            .await;
    });

    ReceiverStream::new(rx)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sample_meta(id: i32, item_type: &str) -> ReferenceMetadata {
        ReferenceMetadata {
            id,
            meeting_id: 1,
            meeting_title: format!("會議 {}", id),
            meeting_date: None,
            item_type: item_type.to_string(),
            proposal_code: None,
            topic: format!("主題 {}", id),
            start_page: 1,
            end_page: 2,
            has_media: false,
        }
    }

    fn sample_proposal(
        id: i32,
        meeting_id: i32,
        start_page: i32,
        end_page: i32,
        item_type: &str,
    ) -> RetrievedProposal {
        RetrievedProposal {
            id,
            meeting_id,
            meeting_title: format!("會議 {}", meeting_id),
            meeting_date: None,
            item_type: item_type.to_string(),
            proposal_code: None,
            topic: format!("主題 {}", id),
            description: Some("內容".to_string()),
            resolution: "決議".to_string(),
            start_page,
            end_page,
            has_media: false,
        }
    }

    #[test]
    fn test_group_proposals_merges_same_file_and_page_only() {
        let items = vec![
            sample_proposal(101, 226, 3, 3, "announcement"),
            sample_proposal(102, 226, 3, 3, "proposal"),
            sample_proposal(103, 226, 6, 6, "proposal"),
            sample_proposal(201, 300, 3, 3, "announcement"),
        ];
        let groups = group_proposals_by_file_and_page(&items);
        assert_eq!(groups.len(), 3);
        assert_eq!(groups[0].metadata.id, 101);
        assert_eq!(groups[0].metadata.item_type, "mixed");
        assert_eq!(groups[0].items.len(), 2);
        assert_eq!(groups[1].metadata.id, 103);
        assert_eq!(groups[2].metadata.id, 201);
    }

    #[test]
    fn test_extract_recent_history_ref_ids() {
        let history = vec![
            ChatMessageInput {
                role: "user".to_string(),
                content: "請問介電電壓規定？".to_string(),
            },
            ChatMessageInput {
                role: "assistant".to_string(),
                content: "依據規定施打電壓為 $(U_{\\mathrm{n}}+1200)$ [REF:989] [REF:990]。".to_string(),
            },
        ];
        let ids = extract_recent_history_ref_ids(&history);
        assert_eq!(ids, vec![989, 990]);
    }

    #[test]
    fn test_extract_cited_ref_ids_single_and_multi() {
        let text = "依據 106 年宣導事項 [REF:12] 與後續決議 [REF: 34, 56] 及 [ref:78、90] 辦理。";
        let ids = extract_cited_ref_ids(text);
        assert_eq!(ids.len(), 5);
        assert!(ids.contains(&12));
        assert!(ids.contains(&34));
        assert!(ids.contains(&56));
        assert!(ids.contains(&78));
        assert!(ids.contains(&90));
    }

    #[test]
    fn test_partition_references_when_none_cited() {
        let all = vec![sample_meta(10, "announcement"), sample_meta(20, "proposal")];
        let split = partition_references(&all, "目前資料庫查無與此問題直接相關的討論議題或宣導事項紀錄。");
        assert!(split.cited.is_empty());
        assert_eq!(split.uncited.len(), 2);
    }

    #[test]
    fn test_partition_references_preserves_order() {
        let all = vec![
            sample_meta(10, "announcement"),
            sample_meta(20, "proposal"),
            sample_meta(30, "proposal"),
        ];
        let split = partition_references(&all, "早期宣導 [REF:10]，後期決議修正 [REF:30]。");
        assert_eq!(split.cited.iter().map(|r| r.id).collect::<Vec<_>>(), vec![10, 30]);
        assert_eq!(split.uncited.iter().map(|r| r.id).collect::<Vec<_>>(), vec![20]);
    }
}
