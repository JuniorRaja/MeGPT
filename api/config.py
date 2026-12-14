from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=(".env", "../.env"), extra="ignore")

    qdrant_url: str = "http://localhost:6333"
    pocketbase_url: str = "http://localhost:8090"

    # ── LLM (OpenAI-compatible, called directly — no proxy) ──────────────────
    # Primary provider: "groq" or "openrouter". The other one is used as a
    # fallback on rate limits / outages when its key is set.
    llm_provider: str = "groq"
    groq_api_key: str = ""
    openrouter_api_key: str = ""
    default_model: str = "openai/gpt-oss-120b"
    judge_model: str = "openai/gpt-oss-20b"
    embed_model: str = "nomic-ai/nomic-embed-text-v1.5-Q"

    # ── Langfuse Cloud tracing (optional; off when keys are empty) ───────────
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_host: str = "https://cloud.langfuse.com"

    # ── PocketBase ───────────────────────────────────────────────────────────
    # Preferred: superuser email/password. The API logs in at startup and
    # again whenever the token expires.
    pb_superuser_email: str = ""
    pb_superuser_password: str = ""
    # Legacy: a hand-pasted token. Used only when email/password are not set.
    pocketbase_token: str = ""

    # ── Voice ────────────────────────────────────────────────────────────────
    # STT uses Groq Whisper (groq_api_key). TTS uses Fish Audio; when it is
    # not configured or fails, the UI falls back to the browser's own voice.
    fish_audio_api_key: str = ""
    fish_audio_voice_id: str = ""

    # Needed in the X-Admin-Key header to call POST /ingest. Empty = ingest off.
    admin_api_key: str = ""

    # Retrieval. A meaning-search score at or above this counts as a confident
    # match. nomic-embed cosine scores for a real match are usually 0.6+; tune
    # with scripts/eval.py.
    retrieval_min_score: float = 0.55
    retrieval_top_k: int = 5

    qdrant_collection: str = "megpt_knowledge"
    embed_dim: int = 768

    github_token: str = ""
    github_username: str = "JuniorRaja"
    # Comma-separated repo names left out of the live GitHub context.
    github_hidden_repos: str = ""

    telegram_bot_token: str = ""
    telegram_chat_id: str = ""


settings = Settings()
