use std::collections::{HashMap, HashSet};

use serde::{Deserialize, Serialize};
use sqlx::PgPool;

use crate::config::AppConfig;
use crate::models::{AppError, RetrievedProposal};

const EXPECTED_DIM: usize = 1024;
const RRF_K: f64 = 60.0;
const TOP_K_FINAL: usize = 15;
const MAX_MERGED_WITH_HISTORY: usize = 16;

#[derive(Serialize)]
struct OllamaEmbedRequest<'a> {
    model: &'a str,
    input: &'a str,
    keep_alive: &'a str,
}

#[derive(Deserialize)]
struct OllamaEmbedResponse {
    embeddings: Vec<Vec<f32>>,
}

pub async fn embed_query(
    http_client: &reqwest::Client,
    config: &AppConfig,
    query: &str,
) -> Result<Vec<f32>, AppError> {
    let url = format!("{}/api/embed", config.ollama_base_url);
    let keep_alive = if config.unload_embed_before_chat {
        "0"
    } else {
        config.ollama_chat_keep_alive.as_str()
    };

    let req_body = OllamaEmbedRequest {
        model: &config.ollama_embed_model,
        input: query,
        keep_alive,
    };

    let resp = http_client
        .post(&url)
        .json(&req_body)
        .send()
        .await?
        .error_for_status()?;

    let parsed: OllamaEmbedResponse = resp.json().await?;
    let vec = parsed
        .embeddings
        .into_iter()
        .next()
        .ok_or_else(|| AppError::Internal("Ollama /api/embed 未回傳向量資料".to_string()))?;

    if vec.len() != EXPECTED_DIM {
        return Err(AppError::Internal(format!(
            "查詢向量維度異常：預期 {}，實得 {}",
            EXPECTED_DIM,
            vec.len()
        )));
    }

    Ok(vec)
}

pub fn format_pgvector(vec: &[f32]) -> String {
    let mut out = String::with_capacity(vec.len() * 11 + 2);
    out.push('[');
    for (idx, val) in vec.iter().enumerate() {
        if idx > 0 {
            out.push(',');
        }
        out.push_str(&format!("{:.8}", val));
    }
    out.push(']');
    out
}

async fn vector_search(pool: &PgPool, vec_literal: &str) -> Result<Vec<RetrievedProposal>, sqlx::Error> {
    sqlx::query_as::<_, RetrievedProposal>(
        r#"
        SELECT
            p.id,
            p.meeting_id,
            m.meeting_title,
            m.meeting_date,
            p.item_type,
            p.proposal_code,
            p.topic,
            p.description,
            p.resolution,
            p.start_page,
            p.end_page,
            p.has_media
        FROM proposals p
        JOIN meetings m ON m.id = p.meeting_id
        WHERE m.status = 'PUBLISHED'
          AND p.embedding IS NOT NULL
          AND (p.embedding <=> $1::vector) < 0.65
        ORDER BY p.embedding <=> $1::vector
        LIMIT 20
        "#,
    )
    .bind(vec_literal)
    .fetch_all(pool)
    .await
}

async fn keyword_search(pool: &PgPool, query: &str) -> Result<Vec<RetrievedProposal>, sqlx::Error> {
    let ilike_pattern = format!("%{}%", query.trim());

    sqlx::query_as::<_, RetrievedProposal>(
        r#"
        WITH doc AS (
            SELECT
                p.id,
                p.meeting_id,
                m.meeting_title,
                m.meeting_date,
                p.item_type,
                p.proposal_code,
                p.topic,
                p.description,
                p.resolution,
                p.start_page,
                p.end_page,
                p.has_media,
                (COALESCE(p.proposal_code, '') || ' ' || p.topic || ' ' || COALESCE(p.description, '') || ' ' || p.resolution) AS full_text,
                p.search_tsv
            FROM proposals p
            JOIN meetings m ON m.id = p.meeting_id
            WHERE m.status = 'PUBLISHED'
        )
        SELECT
            id,
            meeting_id,
            meeting_title,
            meeting_date,
            item_type,
            proposal_code,
            topic,
            description,
            resolution,
            start_page,
            end_page,
            has_media
        FROM doc
        WHERE full_text ILIKE $2
           OR word_similarity($1, full_text) > 0.12
           OR search_tsv @@ plainto_tsquery('simple', $1)
        ORDER BY
            (CASE WHEN full_text ILIKE $2 THEN 2.0 ELSE 0.0 END)
            + word_similarity($1, full_text)
            + COALESCE(ts_rank(search_tsv, plainto_tsquery('simple', $1)), 0.0) DESC
        LIMIT 20
        "#,
    )
    .bind(query.trim())
    .bind(ilike_pattern)
    .fetch_all(pool)
    .await
}

/// 依指定 ID 列表撈取前輪對話已引用之 PUBLISHED 項目，確保多輪追問不會遺失上文文件脈絡
pub async fn fetch_proposals_by_ids(
    pool: &PgPool,
    ids: &[i32],
) -> Result<Vec<RetrievedProposal>, sqlx::Error> {
    if ids.is_empty() {
        return Ok(Vec::new());
    }
    sqlx::query_as::<_, RetrievedProposal>(
        r#"
        SELECT
            p.id,
            p.meeting_id,
            m.meeting_title,
            m.meeting_date,
            p.item_type,
            p.proposal_code,
            p.topic,
            p.description,
            p.resolution,
            p.start_page,
            p.end_page,
            p.has_media
        FROM proposals p
        JOIN meetings m ON m.id = p.meeting_id
        WHERE m.status = 'PUBLISHED'
          AND p.id = ANY($1)
        "#,
    )
    .bind(ids)
    .fetch_all(pool)
    .await
}

fn sort_chronologically(items: &mut [RetrievedProposal]) {
    items.sort_by(|a, b| {
        match (a.meeting_date, b.meeting_date) {
            (Some(da), Some(db)) => da.cmp(&db),
            (Some(_), None) => std::cmp::Ordering::Less,
            (None, Some(_)) => std::cmp::Ordering::Greater,
            (None, None) => std::cmp::Ordering::Equal,
        }
        .then_with(|| a.meeting_id.cmp(&b.meeting_id))
        .then_with(|| a.start_page.cmp(&b.start_page))
        .then_with(|| a.id.cmp(&b.id))
    });
}

/// 合併前輪已引用項目與本輪新檢索命中項目（優先保留前輪引用脈絡，再補入新命中項目，最後統一依時間軸排序）
pub fn merge_with_carry_over_proposals(
    new_hits: Vec<RetrievedProposal>,
    carry_over: Vec<RetrievedProposal>,
) -> Vec<RetrievedProposal> {
    if carry_over.is_empty() {
        return new_hits;
    }
    let mut seen_ids: HashSet<i32> = HashSet::new();
    let mut combined: Vec<RetrievedProposal> = Vec::with_capacity(MAX_MERGED_WITH_HISTORY);

    for item in carry_over.into_iter().take(6) {
        if seen_ids.insert(item.id) {
            combined.push(item);
        }
    }
    for item in new_hits {
        if combined.len() >= MAX_MERGED_WITH_HISTORY {
            break;
        }
        if seen_ids.insert(item.id) {
            combined.push(item);
        }
    }

    sort_chronologically(&mut combined);
    combined
}

/// 混合檢索 (Vector + pg_trgm/tsvector Keyword RRF，同時涵蓋討論議題與宣導事項) -> 取 Top-15 -> 強制依會議日期由舊到新重排
pub async fn hybrid_search_chronological(
    pool: &PgPool,
    http_client: &reqwest::Client,
    config: &AppConfig,
    query: &str,
) -> Result<Vec<RetrievedProposal>, AppError> {
    let query_vec = embed_query(http_client, config, query).await?;
    let vec_literal = format_pgvector(&query_vec);

    let (vec_hits, kw_hits) = tokio::try_join!(
        vector_search(pool, &vec_literal),
        keyword_search(pool, query)
    )?;

    tracing::info!(
        vec_count = vec_hits.len(),
        kw_count = kw_hits.len(),
        "完成平行混合檢索（涵蓋討論議題與宣導事項）"
    );

    let mut rrf_scores: HashMap<i32, f64> = HashMap::new();
    let mut proposals_by_id: HashMap<i32, RetrievedProposal> = HashMap::new();

    for (idx, item) in vec_hits.into_iter().enumerate() {
        let rank = (idx + 1) as f64;
        *rrf_scores.entry(item.id).or_insert(0.0) += 1.0 / (RRF_K + rank);
        proposals_by_id.entry(item.id).or_insert(item);
    }

    for (idx, item) in kw_hits.into_iter().enumerate() {
        let rank = (idx + 1) as f64;
        *rrf_scores.entry(item.id).or_insert(0.0) += 1.0 / (RRF_K + rank);
        proposals_by_id.entry(item.id).or_insert(item);
    }

    let mut ranked_ids: Vec<(i32, f64)> = rrf_scores.into_iter().collect();
    ranked_ids.sort_by(|a, b| b.1.total_cmp(&a.1).then_with(|| a.0.cmp(&b.0)));
    ranked_ids.truncate(TOP_K_FINAL);

    let mut selected: Vec<RetrievedProposal> = ranked_ids
        .into_iter()
        .filter_map(|(id, _)| proposals_by_id.remove(&id))
        .collect();

    sort_chronologically(&mut selected);

    Ok(selected)
}
