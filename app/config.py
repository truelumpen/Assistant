"""All settings, read once from environment variables or a local .env file."""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Public address of the site. Used to build the Google redirect URL
    # and to decide whether cookies must be HTTPS-only.
    base_url: str = "http://localhost:8000"
    # Signs the session cookie. Must be long and random in production.
    session_secret: str

    google_client_id: str = ""
    google_client_secret: str = ""

    ollama_url: str = "http://localhost:11434"
    model: str = "qwen3.5:9b"

    # The GPU serves `max_parallel` replies at once; up to `max_waiting` more
    # queue behind them. Anyone beyond that gets a "high usage" message.
    max_parallel: int = 2
    max_waiting: int = 8

    db_path: str = "data/assistant.db"


settings = Settings()
