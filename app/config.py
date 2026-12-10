"""All settings, read once from environment variables or a local .env file."""

from cryptography.fernet import Fernet
from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

SECRET_CHARS = 32  # shorter than this, a signing secret can be guessed


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Public address of the site. Used to build the Google redirect URL
    # and to decide whether cookies must be HTTPS-only.
    base_url: str = "http://localhost:8000"
    # Signs the session cookie. Must be long and random in production.
    session_secret: str

    google_client_id: str = ""
    google_client_secret: str = ""
    # Who may sign in: email addresses separated by commas. Empty: any Google account.
    allowed_emails: str = ""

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
    # All of one user's uploads together (each file is at most 10 MB). The cloud
    # computer's disk has its own limit, in the manager (COMPUTER_DISK_MB).
    upload_quota_mb: int = 200

    # Speech-to-text runs on the CPU by default, leaving all the VRAM to the chat model.
    whisper_model: str = "small"
    whisper_device: str = "cpu"

    @model_validator(mode="after")
    def usable_secrets(self):
        """The app refuses to start with a secret that protects nothing: whoever
        knows the session secret can sign a cookie for any user id."""
        how = 'python -c "import secrets; print(secrets.token_urlsafe(48))"'
        if len(self.session_secret) < SECRET_CHARS or len(set(self.session_secret)) < 8:
            raise ValueError(f"SESSION_SECRET must be at least {SECRET_CHARS} random characters. Make one with: {how}")
        if self.computer_manager_url and len(self.manager_token) < SECRET_CHARS:
            raise ValueError(f"MANAGER_TOKEN must be at least {SECRET_CHARS} random characters. Make one with: {how}")
        if self.plugin_key:
            try:
                Fernet(self.plugin_key.encode())
            except ValueError:
                raise ValueError("PLUGIN_KEY is not a Fernet key. See .env.example for how to make one.") from None
        return self

    @property
    def db_path(self) -> str:
        return f"{self.data_dir}/assistant.db"


settings = Settings()
