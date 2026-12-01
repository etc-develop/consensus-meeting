use std::env;
use std::path::PathBuf;

#[derive(Clone, Debug)]
pub struct AppConfig {
    pub database_url: String,
    pub ollama_base_url: String,
    pub ollama_chat_llm_model: String,
    pub ollama_embed_model: String,
    pub ollama_num_ctx: u32,
    pub ollama_num_predict: i32,
    pub ollama_chat_keep_alive: String,
    pub ollama_think: bool,
    pub ollama_request_timeout_secs: u64,
    pub unload_embed_before_chat: bool,
    pub backend_host: String,
    pub backend_port: u16,
}

impl AppConfig {
    pub fn from_env() -> Result<Self, String> {
        // 支援從專案根目錄或 backend/ 子目錄啟動時自動讀取 .env
        let cwd_env = PathBuf::from(".env");
        let parent_env = PathBuf::from("..").join(".env");
        if cwd_env.exists() {
            let _ = dotenvy::from_path(&cwd_env);
        } else if parent_env.exists() {
            let _ = dotenvy::from_path(&parent_env);
        } else {
            let _ = dotenvy::dotenv();
        }

        let database_url = env::var("DATABASE_URL")
            .map_err(|_| "缺少必要環境變數 DATABASE_URL".to_string())?;

        let ollama_base_url = env::var("OLLAMA_BASE_URL")
            .unwrap_or_else(|_| "http://localhost:11434".to_string())
            .trim_end_matches('/')
            .to_string();

        let ollama_chat_llm_model = env::var("OLLAMA_CHAT_LLM_MODEL")
            .unwrap_or_else(|_| "qwen3.5:9b".to_string());

        let ollama_embed_model = env::var("OLLAMA_EMBED_MODEL")
            .unwrap_or_else(|_| "bge-m3".to_string());

        let ollama_num_ctx = env::var("OLLAMA_NUM_CTX")
            .ok()
            .and_then(|v| v.parse::<u32>().ok())
            .unwrap_or(16384);

        let ollama_num_predict = env::var("OLLAMA_NUM_PREDICT")
            .ok()
            .and_then(|v| v.parse::<i32>().ok())
            .unwrap_or(4096);

        let ollama_chat_keep_alive = env::var("OLLAMA_CHAT_KEEP_ALIVE")
            .unwrap_or_else(|_| "10m".to_string());

        let ollama_think = env::var("OLLAMA_THINK")
            .ok()
            .map(|v| matches!(v.trim().to_ascii_lowercase().as_str(), "1" | "true" | "yes" | "on"))
            .unwrap_or(false);

        let ollama_request_timeout_secs = env::var("OLLAMA_REQUEST_TIMEOUT_SECS")
            .ok()
            .and_then(|v| v.parse::<u64>().ok())
            .unwrap_or(300);

        // 若選用 14b 等大型模型，預設在啟動問答前先卸載 embedding 模型以避免 12GB VRAM 擠壓；亦可由環境變數強制覆寫
        let default_unload = ollama_chat_llm_model.contains("14b");
        let unload_embed_before_chat = env::var("OLLAMA_UNLOAD_EMBED_BEFORE_CHAT")
            .ok()
            .map(|v| matches!(v.trim().to_ascii_lowercase().as_str(), "1" | "true" | "yes" | "on"))
            .unwrap_or(default_unload);

        let backend_host = env::var("BACKEND_HOST").unwrap_or_else(|_| "0.0.0.0".to_string());
        let backend_port = env::var("BACKEND_PORT")
            .ok()
            .and_then(|v| v.parse::<u16>().ok())
            .unwrap_or(3000);

        Ok(Self {
            database_url,
            ollama_base_url,
            ollama_chat_llm_model,
            ollama_embed_model,
            ollama_num_ctx,
            ollama_num_predict,
            ollama_chat_keep_alive,
            ollama_think,
            ollama_request_timeout_secs,
            unload_embed_before_chat,
            backend_host,
            backend_port,
        })
    }
}
