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
    # Context window in tokens. Ollama's default is too small for web pages and tool results.
    num_ctx: int = 16384

    searxng_url: str = "http://localhost:8888"

    # The GPU serves `max_parallel` replies at once; up to `max_waiting` more
    # queue behind them. Anyone beyond that gets a "high usage" message.
    max_parallel: int = 2
    max_waiting: int = 8

    # Encrypts plugin credentials (OAuth tokens) in the database. Generate with:
    #   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
    plugin_key: str = ""

    # Plugins whose keys are missing are shown as "not set up on this server".
    github_client_id: str = ""
    github_client_secret: str = ""
    notion_client_id: str = ""
    notion_client_secret: str = ""
    telegram_bot_token: str = ""
    telegram_bot_username: str = ""

    # Calendar, Gmail and Drive stay hidden until the Google app is published:
    # before that, Google blocks everyone who isn't a test user.
    google_published: bool = False
    scheduler: bool = True  # run scheduled tasks (off in tests)

    # Maps Embed key. It's visible in the page, so restrict it to this site in Google Cloud.
    google_maps_key: str = ""

    # The computer manager (sandbox/manager) and the token that proves we're the app.
    computer_manager_url: str = ""
    manager_token: str = ""

    # Shown on the Privacy and Terms pages as the way to reach the owner.
    contact_email: str = ""

    # Everything the app stores lives here: the database, uploads, the speech model.
    data_dir: str = "data"

    # Speech-to-text runs on the CPU by default, leaving all the VRAM to the chat model.
    whisper_model: str = "small"
    whisper_device: str = "cpu"

    @property
    def db_path(self) -> str:
        return f"{self.data_dir}/assistant.db"


settings = Settings()
