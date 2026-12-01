use std::io::SeekFrom;
use std::path::PathBuf;
use std::sync::Arc;
use std::time::Duration;

use axum::body::Body;
use axum::extract::{Path, Query, State};
use axum::http::{header, HeaderMap, HeaderValue, StatusCode};
use axum::response::sse::{KeepAlive, Sse};
use axum::response::{IntoResponse, Response};
use axum::Json;
use tokio::fs::File;
use tokio::io::{AsyncReadExt, AsyncSeekExt};
use tokio_util::io::ReaderStream;

use crate::llm::{
    extract_recent_history_ref_ids, rewrite_followup_query, stream_chat_response,
};
use crate::models::{
    AdminActionResponse, AdminProposalItem, AppError, ChatRequest, HealthResponse, MeetingRecord,
    MeetingsListQuery, PaginatedMeetingsResponse, PublishMeetingRequest, SampleQuestionItem,
    SampleQuestionsQuery, UpsertProposalRequest,
};
use crate::search::{
    embed_query, fetch_proposals_by_ids, format_pgvector, hybrid_search_chronological,
    merge_with_carry_over_proposals,
};
use crate::AppState;

pub async fn health_handler(State(state): State<Arc<AppState>>) -> Result<Json<HealthResponse>, AppError> {
    sqlx::query("SELECT 1").execute(&state.db).await?;
    Ok(Json(HealthResponse {
        status: "ok",
        chat_model: state.config.ollama_chat_llm_model.clone(),
        embed_model: state.config.ollama_embed_model.clone(),
    }))
}

pub async fn list_meetings_handler(
    State(state): State<Arc<AppState>>,
    Query(params): Query<MeetingsListQuery>,
) -> Result<Json<PaginatedMeetingsResponse>, AppError> {
    let limit = params.limit.clamp(1, 200);
    let offset = params.offset.max(0);
    let status_filter = params.status.trim().to_ascii_uppercase();
    let filter_all_status = status_filter == "ALL";

    let kw = params
        .q
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(|s| format!("%{}%", s));

    let (total,): (i64,) = sqlx::query_as(
        r#"
        SELECT COUNT(*)
        FROM meetings m
        WHERE ($1 OR m.status = $2)
          AND (
              $3::text IS NULL
              OR (
                  m.meeting_title
                  || ' '
                  || COALESCE(TO_CHAR(m.meeting_date, 'YYYY-MM-DD'), '')
                  || ' '
                  || COALESCE(((EXTRACT(YEAR FROM m.meeting_date)::int - 1911)::text || '年'), '')
              ) ILIKE $3
          )
        "#,
    )
    .bind(filter_all_status)
    .bind(&status_filter)
    .bind(&kw)
    .fetch_one(&state.db)
    .await?;

    let items = sqlx::query_as::<_, MeetingRecord>(
        r#"
        SELECT
            m.id,
            m.meeting_title,
            m.meeting_date,
            m.source_url,
            m.total_pages,
            m.status,
            m.review_reason,
            COUNT(p.id) AS proposal_count,
            COUNT(p.id) FILTER (WHERE p.item_type = 'proposal') AS discussion_count,
            COUNT(p.id) FILTER (WHERE p.item_type = 'announcement') AS announcement_count,
            m.created_at
        FROM meetings m
        LEFT JOIN proposals p ON p.meeting_id = m.id
        WHERE ($1 OR m.status = $2)
          AND (
              $3::text IS NULL
              OR (
                  m.meeting_title
                  || ' '
                  || COALESCE(TO_CHAR(m.meeting_date, 'YYYY-MM-DD'), '')
                  || ' '
                  || COALESCE(((EXTRACT(YEAR FROM m.meeting_date)::int - 1911)::text || '年'), '')
              ) ILIKE $3
          )
        GROUP BY m.id
        ORDER BY m.meeting_date DESC NULLS LAST, m.id DESC
        LIMIT $4 OFFSET $5
        "#,
    )
    .bind(filter_all_status)
    .bind(&status_filter)
    .bind(&kw)
    .bind(limit)
    .bind(offset)
    .fetch_all(&state.db)
    .await?;

    let has_more = offset + (items.len() as i64) < total;

    Ok(Json(PaginatedMeetingsResponse {
        items,
        total,
        has_more,
    }))
}

pub async fn sample_questions_handler(
    State(state): State<Arc<AppState>>,
    Query(params): Query<SampleQuestionsQuery>,
) -> Result<Json<Vec<SampleQuestionItem>>, AppError> {
    let limit = params.limit.clamp(1, 12);
    let excluded_ids: Vec<i32> = params
        .exclude
        .as_deref()
        .unwrap_or("")
        .split(',')
        .filter_map(|s| s.trim().parse::<i32>().ok())
        .collect();

    let mut rows = sqlx::query_as::<_, SampleQuestionItem>(
        r#"
        SELECT
            sq.id,
            sq.meeting_id,
            m.meeting_title,
            m.meeting_date,
            sq.question
        FROM sample_questions sq
        JOIN meetings m ON m.id = sq.meeting_id
        WHERE m.status = 'PUBLISHED'
          AND NOT (sq.id = ANY($1))
        ORDER BY RANDOM()
        LIMIT $2
        "#,
    )
    .bind(&excluded_ids)
    .bind(limit)
    .fetch_all(&state.db)
    .await?;

    // 若資料庫題庫總數較少導致排除後不足 limit 題，自動從其餘題目補足
    if (rows.len() as i64) < limit && !excluded_ids.is_empty() {
        let remaining = limit - (rows.len() as i64);
        let already_picked: Vec<i32> = rows.iter().map(|r| r.id).collect();
        let mut fallback_rows = sqlx::query_as::<_, SampleQuestionItem>(
            r#"
            SELECT
                sq.id,
                sq.meeting_id,
                m.meeting_title,
                m.meeting_date,
                sq.question
            FROM sample_questions sq
            JOIN meetings m ON m.id = sq.meeting_id
            WHERE m.status = 'PUBLISHED'
              AND NOT (sq.id = ANY($1))
            ORDER BY RANDOM()
            LIMIT $2
            "#,
        )
        .bind(&already_picked)
        .bind(remaining)
        .fetch_all(&state.db)
        .await?;
        rows.append(&mut fallback_rows);
    }

    Ok(Json(rows))
}

pub async fn chat_handler(
    State(state): State<Arc<AppState>>,
    Json(payload): Json<ChatRequest>,
) -> Result<Response, AppError> {
    let trimmed_query = payload.query.trim();
    if trimmed_query.is_empty() {
        return Err(AppError::BadRequest("查詢問題 (query) 不可為空白".to_string()));
    }

    tracing::info!(
        query = %trimmed_query,
        history_turns = payload.history.len(),
        "收到 /api/chat 查詢請求"
    );

    // 1. 若為多輪連續對話追問，先結合對話歷史改寫為完整獨立檢索句，同時保留前輪實際引用過的文件脈絡
    let effective_search_query = if payload.history.is_empty() {
        trimmed_query.to_string()
    } else {
        rewrite_followup_query(
            &state.http_client,
            &state.config,
            trimmed_query,
            &payload.history,
        )
        .await
    };

    let carry_ids = extract_recent_history_ref_ids(&payload.history);
    let (new_hits, carry_proposals) = tokio::try_join!(
        hybrid_search_chronological(
            &state.db,
            &state.http_client,
            &state.config,
            &effective_search_query,
        ),
        async {
            fetch_proposals_by_ids(&state.db, &carry_ids)
                .await
                .map_err(AppError::from)
        }
    )?;

    let proposals = merge_with_carry_over_proposals(new_hits, carry_proposals);

    tracing::info!(
        matched = proposals.len(),
        carried_over = carry_ids.len(),
        "完成多輪脈絡融合與時間軸重排檢索，準備啟動 SSE 串流"
    );

    let stream = stream_chat_response(
        state.http_client.clone(),
        state.config.clone(),
        trimmed_query.to_string(),
        payload.history,
        proposals,
    );

    let sse = Sse::new(stream).keep_alive(
        KeepAlive::new()
            .interval(Duration::from_secs(15))
            .text("keep-alive"),
    );

    Ok(sse.into_response())
}

fn parse_byte_range(range_header: &str, file_size: u64) -> Option<(u64, u64)> {
    let prefix = "bytes=";
    if !range_header.starts_with(prefix) || file_size == 0 {
        return None;
    }
    let spec = range_header[prefix.len()..].split(',').next()?.trim();
    let (start_str, end_str) = spec.split_once('-')?;

    if start_str.is_empty() {
        let suffix_len = end_str.parse::<u64>().ok()?;
        if suffix_len == 0 {
            return None;
        }
        let start = file_size.saturating_sub(suffix_len);
        Some((start, file_size - 1))
    } else {
        let start = start_str.parse::<u64>().ok()?;
        if start >= file_size {
            return None;
        }
        let end = if end_str.is_empty() {
            file_size - 1
        } else {
            end_str.parse::<u64>().ok()?.min(file_size - 1)
        };
        if start > end {
            return None;
        }
        Some((start, end))
    }
}

pub async fn serve_pdf_file_handler(
    State(state): State<Arc<AppState>>,
    Path(meeting_id): Path<i32>,
    headers: HeaderMap,
) -> Result<Response, AppError> {
    let row: Option<(String,)> =
        sqlx::query_as("SELECT file_path FROM meetings WHERE id = $1")
            .bind(meeting_id)
            .fetch_optional(&state.db)
            .await?;

    let (raw_path,) = row.ok_or_else(|| {
        AppError::NotFound(format!("找不到會議紀錄 ID: {}", meeting_id))
    })?;

    let pdf_path = PathBuf::from(&raw_path);
    if !pdf_path.is_file() {
        return Err(AppError::NotFound(format!(
            "本地實體 PDF 檔案不存在: {}",
            raw_path
        )));
    }

    let mut file = File::open(&pdf_path).await?;
    let metadata = file.metadata().await?;
    let file_size = metadata.len();

    let range_str = headers
        .get(header::RANGE)
        .and_then(|v| v.to_str().ok());

    if let Some(r_str) = range_str {
        if let Some((start, end)) = parse_byte_range(r_str, file_size) {
            let chunk_len = end - start + 1;
            file.seek(SeekFrom::Start(start)).await?;
            let limited_reader = file.take(chunk_len);
            let body = Body::from_stream(ReaderStream::new(limited_reader));

            let content_range = format!("bytes {}-{}/{}", start, end, file_size);
            let resp = Response::builder()
                .status(StatusCode::PARTIAL_CONTENT)
                .header(header::CONTENT_TYPE, "application/pdf")
                .header(header::ACCEPT_RANGES, "bytes")
                .header(header::CONTENT_LENGTH, chunk_len.to_string())
                .header(header::CONTENT_RANGE, content_range)
                .header(header::CONTENT_DISPOSITION, "inline")
                .body(body)
                .map_err(|e| AppError::Internal(format!("建構 HTTP 206 回應失敗: {}", e)))?;

            return Ok(resp);
        } else {
            let content_range = format!("bytes */{}", file_size);
            let mut resp = Response::new(Body::empty());
            *resp.status_mut() = StatusCode::RANGE_NOT_SATISFIABLE;
            if let Ok(val) = HeaderValue::from_str(&content_range) {
                resp.headers_mut().insert(header::CONTENT_RANGE, val);
            }
            return Ok(resp);
        }
    }

    let body = Body::from_stream(ReaderStream::new(file));
    let resp = Response::builder()
        .status(StatusCode::OK)
        .header(header::CONTENT_TYPE, "application/pdf")
        .header(header::ACCEPT_RANGES, "bytes")
        .header(header::CONTENT_LENGTH, file_size.to_string())
        .header(header::CONTENT_DISPOSITION, "inline")
        .body(body)
        .map_err(|e| AppError::Internal(format!("建構 PDF 回應失敗: {}", e)))?;

    Ok(resp)
}

struct ValidatedProposalFields {
    item_type: String,
    proposal_code: Option<String>,
    topic: String,
    description: Option<String>,
    resolution: String,
}

fn validate_proposal_payload(
    payload: &UpsertProposalRequest,
    total_pages: i32,
) -> Result<ValidatedProposalFields, AppError> {
    let item_type = payload.item_type.trim().to_string();
    if item_type != "proposal" && item_type != "announcement" {
        return Err(AppError::BadRequest(
            "item_type 必須為 'proposal' 或 'announcement'".to_string(),
        ));
    }

    let topic = payload.topic.trim().to_string();
    if topic.is_empty() {
        return Err(AppError::BadRequest("主題/案由 (topic) 不可為空白".to_string()));
    }

    let proposal_code = payload
        .proposal_code
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(str::to_string);

    let description_trimmed = payload
        .description
        .as_deref()
        .map(str::trim)
        .unwrap_or("")
        .to_string();
    let resolution_trimmed = payload
        .resolution
        .as_deref()
        .map(str::trim)
        .unwrap_or("")
        .to_string();

    if item_type == "proposal" && resolution_trimmed.is_empty() {
        return Err(AppError::BadRequest(
            "討論議題 (proposal) 之決議 (resolution) 不可為空白".to_string(),
        ));
    }
    if item_type == "announcement" && description_trimmed.is_empty() {
        return Err(AppError::BadRequest(
            "宣導事項 (announcement) 之內容 (description) 不可為空白".to_string(),
        ));
    }

    if payload.start_page < 1
        || payload.end_page < payload.start_page
        || payload.end_page > total_pages
    {
        return Err(AppError::BadRequest(format!(
            "頁碼區間異常 ({}~{})，總頁數為 {}",
            payload.start_page, payload.end_page, total_pages
        )));
    }

    let description = if description_trimmed.is_empty() {
        None
    } else {
        Some(description_trimmed)
    };
    let resolution = if item_type == "announcement" {
        String::new()
    } else {
        resolution_trimmed
    };

    Ok(ValidatedProposalFields {
        item_type,
        proposal_code,
        topic,
        description,
        resolution,
    })
}

async fn try_compute_pgvector(
    state: &AppState,
    fields: &ValidatedProposalFields,
) -> Option<String> {
    let type_tag = if fields.item_type == "announcement" {
        "【宣導事項】"
    } else {
        "【討論議題】"
    };
    let code_prefix = fields
        .proposal_code
        .as_deref()
        .map(|c| format!("{} ", c))
        .unwrap_or_default();
    let header = format!("{}{}{}", type_tag, code_prefix, fields.topic)
        .trim()
        .to_string();

    let mut parts = vec![header];
    if let Some(desc) = fields.description.as_deref().map(str::trim).filter(|s| !s.is_empty()) {
        parts.push(desc.to_string());
    }
    if !fields.resolution.trim().is_empty() {
        parts.push(fields.resolution.trim().to_string());
    }
    let combined = parts.join("\n");

    match embed_query(&state.http_client, &state.config, &combined).await {
        Ok(vec) => Some(format_pgvector(&vec)),
        Err(err) => {
            tracing::warn!("管理後台更新項目向量失敗（仍保留文字寫入）: {}", err);
            None
        }
    }
}

pub async fn admin_list_meeting_proposals_handler(
    State(state): State<Arc<AppState>>,
    Path(meeting_id): Path<i32>,
) -> Result<Json<Vec<AdminProposalItem>>, AppError> {
    let exists: Option<(i32,)> = sqlx::query_as("SELECT id FROM meetings WHERE id = $1")
        .bind(meeting_id)
        .fetch_optional(&state.db)
        .await?;
    if exists.is_none() {
        return Err(AppError::NotFound(format!("找不到會議紀錄 id={}", meeting_id)));
    }

    let rows = sqlx::query_as::<_, AdminProposalItem>(
        r#"
        SELECT
            id,
            meeting_id,
            item_type,
            proposal_code,
            topic,
            description,
            resolution,
            start_page,
            end_page,
            has_media
        FROM proposals
        WHERE meeting_id = $1
        ORDER BY start_page ASC, id ASC
        "#,
    )
    .bind(meeting_id)
    .fetch_all(&state.db)
    .await?;

    Ok(Json(rows))
}

pub async fn admin_create_proposal_handler(
    State(state): State<Arc<AppState>>,
    Path(meeting_id): Path<i32>,
    Json(payload): Json<UpsertProposalRequest>,
) -> Result<Json<AdminProposalItem>, AppError> {
    let meeting: Option<(i32,)> = sqlx::query_as("SELECT total_pages FROM meetings WHERE id = $1")
        .bind(meeting_id)
        .fetch_optional(&state.db)
        .await?;
    let (total_pages,) =
        meeting.ok_or_else(|| AppError::NotFound(format!("找不到會議紀錄 id={}", meeting_id)))?;

    let fields = validate_proposal_payload(&payload, total_pages)?;
    let vec_literal = try_compute_pgvector(&state, &fields).await;

    let created = sqlx::query_as::<_, AdminProposalItem>(
        r#"
        INSERT INTO proposals (
            meeting_id, item_type, proposal_code, topic, description,
            resolution, start_page, end_page, has_media, embedding
        )
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10::vector)
        RETURNING
            id, meeting_id, item_type, proposal_code, topic,
            description, resolution, start_page, end_page, has_media
        "#,
    )
    .bind(meeting_id)
    .bind(&fields.item_type)
    .bind(&fields.proposal_code)
    .bind(&fields.topic)
    .bind(&fields.description)
    .bind(&fields.resolution)
    .bind(payload.start_page)
    .bind(payload.end_page)
    .bind(payload.has_media)
    .bind(vec_literal)
    .fetch_one(&state.db)
    .await?;

    Ok(Json(created))
}

pub async fn admin_update_proposal_handler(
    State(state): State<Arc<AppState>>,
    Path(proposal_id): Path<i32>,
    Json(payload): Json<UpsertProposalRequest>,
) -> Result<Json<AdminProposalItem>, AppError> {
    let row: Option<(i32,)> = sqlx::query_as(
        r#"
        SELECT m.total_pages
        FROM proposals p
        JOIN meetings m ON m.id = p.meeting_id
        WHERE p.id = $1
        "#,
    )
    .bind(proposal_id)
    .fetch_optional(&state.db)
    .await?;
    let (total_pages,) =
        row.ok_or_else(|| AppError::NotFound(format!("找不到提案/宣導項目 id={}", proposal_id)))?;

    let fields = validate_proposal_payload(&payload, total_pages)?;
    let vec_literal = try_compute_pgvector(&state, &fields).await;

    let updated = sqlx::query_as::<_, AdminProposalItem>(
        r#"
        UPDATE proposals
        SET
            item_type = $2,
            proposal_code = $3,
            topic = $4,
            description = $5,
            resolution = $6,
            start_page = $7,
            end_page = $8,
            has_media = $9,
            embedding = COALESCE($10::vector, embedding)
        WHERE id = $1
        RETURNING
            id, meeting_id, item_type, proposal_code, topic,
            description, resolution, start_page, end_page, has_media
        "#,
    )
    .bind(proposal_id)
    .bind(&fields.item_type)
    .bind(&fields.proposal_code)
    .bind(&fields.topic)
    .bind(&fields.description)
    .bind(&fields.resolution)
    .bind(payload.start_page)
    .bind(payload.end_page)
    .bind(payload.has_media)
    .bind(vec_literal)
    .fetch_one(&state.db)
    .await?;

    Ok(Json(updated))
}

pub async fn admin_delete_proposal_handler(
    State(state): State<Arc<AppState>>,
    Path(proposal_id): Path<i32>,
) -> Result<Json<AdminActionResponse>, AppError> {
    let result = sqlx::query("DELETE FROM proposals WHERE id = $1")
        .bind(proposal_id)
        .execute(&state.db)
        .await?;
    if result.rows_affected() == 0 {
        return Err(AppError::NotFound(format!("找不到提案/宣導項目 id={}", proposal_id)));
    }
    Ok(Json(AdminActionResponse {
        ok: true,
        message: "已刪除項目".to_string(),
        embedding_updated: None,
    }))
}

pub async fn admin_publish_meeting_handler(
    State(state): State<Arc<AppState>>,
    Path(meeting_id): Path<i32>,
    payload: Option<Json<PublishMeetingRequest>>,
) -> Result<Json<AdminActionResponse>, AppError> {
    let count_row: Option<(i64,)> = sqlx::query_as(
        r#"
        SELECT (SELECT COUNT(*) FROM proposals WHERE meeting_id = m.id)
        FROM meetings m
        WHERE m.id = $1
        "#,
    )
    .bind(meeting_id)
    .fetch_optional(&state.db)
    .await?;

    let (proposal_count,) =
        count_row.ok_or_else(|| AppError::NotFound(format!("找不到會議紀錄 id={}", meeting_id)))?;
    if proposal_count == 0 {
        return Err(AppError::BadRequest(
            "此會議目前沒有任何討論議題或宣導事項，無法直接核准上架".to_string(),
        ));
    }

    let req = payload.map(|Json(p)| p);
    let custom_title = req
        .as_ref()
        .and_then(|r| r.meeting_title.as_deref())
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(str::to_string);
    let custom_date = req.and_then(|r| r.meeting_date);

    sqlx::query(
        r#"
        UPDATE meetings
        SET
            status = 'PUBLISHED',
            review_reason = NULL,
            meeting_title = COALESCE($2, meeting_title),
            meeting_date = COALESCE($3, meeting_date)
        WHERE id = $1
        "#,
    )
    .bind(meeting_id)
    .bind(custom_title)
    .bind(custom_date)
    .execute(&state.db)
    .await?;

    Ok(Json(AdminActionResponse {
        ok: true,
        message: "已核准上架為 PUBLISHED".to_string(),
        embedding_updated: None,
    }))
}
