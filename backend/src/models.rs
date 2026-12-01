use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};
use axum::Json;
use chrono::{DateTime, NaiveDate, Utc};
use serde::{Deserialize, Serialize};
use sqlx::FromRow;
use thiserror::Error;

#[derive(Debug, Error)]
pub enum AppError {
    #[error("資料庫查詢錯誤: {0}")]
    Database(#[from] sqlx::Error),

    #[error("推論服務連線錯誤: {0}")]
    UpstreamHttp(#[from] reqwest::Error),

    #[error("請求參數錯誤: {0}")]
    BadRequest(String),

    #[error("找不到指定資源: {0}")]
    NotFound(String),

    #[error("檔案讀取錯誤: {0}")]
    Io(#[from] std::io::Error),

    #[error("內部處理錯誤: {0}")]
    Internal(String),
}

#[derive(Serialize)]
struct ErrorResponse {
    error: String,
}

impl IntoResponse for AppError {
    fn into_response(self) -> Response {
        let status = match &self {
            AppError::BadRequest(_) => StatusCode::BAD_REQUEST,
            AppError::NotFound(_) => StatusCode::NOT_FOUND,
            AppError::Database(_)
            | AppError::UpstreamHttp(_)
            | AppError::Io(_)
            | AppError::Internal(_) => StatusCode::INTERNAL_SERVER_ERROR,
        };
        tracing::error!(status = %status, error = %self, "API request failed");
        (
            status,
            Json(ErrorResponse {
                error: self.to_string(),
            }),
        )
            .into_response()
    }
}

#[derive(Debug, Serialize)]
pub struct HealthResponse {
    pub status: &'static str,
    pub chat_model: String,
    pub embed_model: String,
}

#[derive(Debug, Deserialize)]
pub struct ChatMessageInput {
    pub role: String,
    pub content: String,
}

#[derive(Debug, Deserialize)]
pub struct ChatRequest {
    pub query: String,
    #[serde(default)]
    pub history: Vec<ChatMessageInput>,
}

fn default_published_status() -> String {
    "PUBLISHED".to_string()
}

fn default_meetings_limit() -> i64 {
    30
}

#[derive(Debug, Deserialize)]
pub struct MeetingsListQuery {
    #[serde(default = "default_published_status")]
    pub status: String,
    #[serde(default)]
    pub q: Option<String>,
    #[serde(default = "default_meetings_limit")]
    pub limit: i64,
    #[serde(default)]
    pub offset: i64,
}

#[derive(Debug, Clone, Serialize, FromRow)]
pub struct MeetingRecord {
    pub id: i32,
    pub meeting_title: String,
    pub meeting_date: Option<NaiveDate>,
    pub source_url: Option<String>,
    pub total_pages: i32,
    pub status: String,
    pub review_reason: Option<String>,
    pub proposal_count: i64,
    pub discussion_count: i64,
    pub announcement_count: i64,
    pub created_at: DateTime<Utc>,
}

#[derive(Debug, Serialize)]
pub struct PaginatedMeetingsResponse {
    pub items: Vec<MeetingRecord>,
    pub total: i64,
    pub has_more: bool,
}

fn default_sample_limit() -> i64 {
    4
}

#[derive(Debug, Deserialize)]
pub struct SampleQuestionsQuery {
    #[serde(default = "default_sample_limit")]
    pub limit: i64,
    #[serde(default)]
    pub exclude: Option<String>,
}

#[derive(Debug, Clone, Serialize, FromRow)]
pub struct SampleQuestionItem {
    pub id: i32,
    pub meeting_id: i32,
    pub meeting_title: String,
    pub meeting_date: Option<NaiveDate>,
    pub question: String,
}

#[derive(Debug, Clone, FromRow)]
pub struct RetrievedProposal {
    pub id: i32,
    pub meeting_id: i32,
    pub meeting_title: String,
    pub meeting_date: Option<NaiveDate>,
    pub item_type: String,
    pub proposal_code: Option<String>,
    pub topic: String,
    pub description: Option<String>,
    pub resolution: String,
    pub start_page: i32,
    pub end_page: i32,
    pub has_media: bool,
}

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct ReferenceMetadata {
    pub id: i32,
    pub meeting_id: i32,
    pub meeting_title: String,
    pub meeting_date: Option<NaiveDate>,
    pub item_type: String,
    pub proposal_code: Option<String>,
    pub topic: String,
    pub start_page: i32,
    pub end_page: i32,
    pub has_media: bool,
}

impl From<&RetrievedProposal> for ReferenceMetadata {
    fn from(p: &RetrievedProposal) -> Self {
        Self {
            id: p.id,
            meeting_id: p.meeting_id,
            meeting_title: p.meeting_title.clone(),
            meeting_date: p.meeting_date,
            item_type: p.item_type.clone(),
            proposal_code: p.proposal_code.clone(),
            topic: p.topic.clone(),
            start_page: p.start_page,
            end_page: p.end_page,
            has_media: p.has_media,
        }
    }
}

#[derive(Debug, Clone, Serialize)]
pub struct ReferencesSplitPayload {
    pub cited: Vec<ReferenceMetadata>,
    pub uncited: Vec<ReferenceMetadata>,
}

#[derive(Debug, Clone, Serialize, FromRow)]
pub struct AdminProposalItem {
    pub id: i32,
    pub meeting_id: i32,
    pub item_type: String,
    pub proposal_code: Option<String>,
    pub topic: String,
    pub description: Option<String>,
    pub resolution: String,
    pub start_page: i32,
    pub end_page: i32,
    pub has_media: bool,
}

#[derive(Debug, Deserialize)]
pub struct UpsertProposalRequest {
    pub item_type: String,
    #[serde(default)]
    pub proposal_code: Option<String>,
    pub topic: String,
    #[serde(default)]
    pub description: Option<String>,
    #[serde(default)]
    pub resolution: Option<String>,
    pub start_page: i32,
    pub end_page: i32,
    #[serde(default)]
    pub has_media: bool,
}

#[derive(Debug, Deserialize)]
pub struct PublishMeetingRequest {
    #[serde(default)]
    pub meeting_title: Option<String>,
    #[serde(default)]
    pub meeting_date: Option<NaiveDate>,
}

#[derive(Debug, Serialize)]
pub struct AdminActionResponse {
    pub ok: bool,
    pub message: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub embedding_updated: Option<bool>,
}
