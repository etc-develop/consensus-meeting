mod config;
mod db;
mod handlers;
mod llm;
mod models;
mod search;

use std::net::SocketAddr;
use std::sync::Arc;
use std::time::Duration;

use axum::http::{header, Method};
use axum::routing::{get, post, put};
use axum::Router;
use sqlx::PgPool;
use tower_http::cors::{Any, CorsLayer};
use tower_http::trace::TraceLayer;
use tracing_subscriber::EnvFilter;

use crate::config::AppConfig;
use crate::handlers::{
    admin_create_proposal_handler, admin_delete_proposal_handler,
    admin_list_meeting_proposals_handler, admin_publish_meeting_handler,
    admin_update_proposal_handler, chat_handler, health_handler, list_meetings_handler,
    sample_questions_handler, serve_pdf_file_handler,
};

pub struct AppState {
    pub config: AppConfig,
    pub db: PgPool,
    pub http_client: reqwest::Client,
}

#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    tracing_subscriber::fmt()
        .with_env_filter(
            EnvFilter::try_from_default_env()
                .unwrap_or_else(|_| EnvFilter::new("info,tower_http=info")),
        )
        .init();

    let config = AppConfig::from_env().map_err(|e| {
        tracing::error!("載入設定失敗: {}", e);
        e
    })?;

    let db = db::create_pool(&config.database_url).await.map_err(|e| {
        tracing::error!("無法建立 PostgreSQL 連線池: {}", e);
        e
    })?;

    // 注意：不可使用 `.timeout()` 總時長限制，否則長篇 SSE 串流回答超過時限會被中途截斷；
    // 改用 `read_timeout` 僅在模型連續無輸出（閒置）超過時限時才中止。
    let http_client = reqwest::Client::builder()
        .read_timeout(Duration::from_secs(config.ollama_request_timeout_secs))
        .connect_timeout(Duration::from_secs(15))
        .build()?;

    let bind_addr: SocketAddr = format!("{}:{}", config.backend_host, config.backend_port)
        .parse()
        .map_err(|e| format!("無效的監聽位址 {}:{}: {}", config.backend_host, config.backend_port, e))?;

    tracing::info!(
        listen = %bind_addr,
        chat_model = %config.ollama_chat_llm_model,
        embed_model = %config.ollama_embed_model,
        "啟動一致性會議紀錄查詢平台 Rust Axum 後端服務"
    );

    let state = Arc::new(AppState {
        config,
        db,
        http_client,
    });

    let cors = CorsLayer::new()
        .allow_origin(Any)
        .allow_methods([
            Method::GET,
            Method::POST,
            Method::PUT,
            Method::DELETE,
            Method::HEAD,
            Method::OPTIONS,
        ])
        .allow_headers(Any)
        .expose_headers([
            header::ACCEPT_RANGES,
            header::CONTENT_RANGE,
            header::CONTENT_LENGTH,
            header::CONTENT_DISPOSITION,
        ]);

    let app = Router::new()
        .route("/api/health", get(health_handler))
        .route("/api/meetings", get(list_meetings_handler))
        .route("/api/sample-questions", get(sample_questions_handler))
        .route("/api/chat", post(chat_handler))
        .route("/api/files/{meeting_id}", get(serve_pdf_file_handler))
        .route(
            "/api/admin/meetings/{meeting_id}/proposals",
            get(admin_list_meeting_proposals_handler).post(admin_create_proposal_handler),
        )
        .route(
            "/api/admin/meetings/{meeting_id}/publish",
            post(admin_publish_meeting_handler),
        )
        .route(
            "/api/admin/proposals/{proposal_id}",
            put(admin_update_proposal_handler).delete(admin_delete_proposal_handler),
        )
        .layer(cors)
        .layer(TraceLayer::new_for_http())
        .with_state(state);

    let listener = tokio::net::TcpListener::bind(bind_addr).await?;
    axum::serve(listener, app).await?;

    Ok(())
}
