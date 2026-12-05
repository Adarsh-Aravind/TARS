from pydantic_settings import BaseSettings, SettingsConfigDict
from typing import Optional

class Settings(BaseSettings):
    # LLM Settings
    LLM_PROVIDER: str = "groq"  # groq, ollama, openai, gemini
    LLM_MODEL: str = "llama-3.3-70b-versatile"  # Groq default; reliable tool calling
    TEMPERATURE: float = 0.1
    OLLAMA_BASE_URL: str = "http://localhost:11434"
    GROQ_BASE_URL: str = "https://api.groq.com/openai/v1"

    # API Keys for Cloud Fallback
    GROQ_API_KEY: Optional[str] = None
    OPENAI_API_KEY: Optional[str] = None
    GEMINI_API_KEY: Optional[str] = None

    MAX_TOKENS: int = 1024
    RATE_LIMIT_RPM: int = 60
    SQLITE_PATH: str = "./tars.db"
    WHISPER_MODEL: str = "small.en"
    WHISPER_DEVICE: str = "auto"  # auto (GPU if it works, else CPU), cuda, cpu
    # Live info. HOME_LOCATION is the default city for weather ("Kochi, India");
    # empty means TARS asks. NEWS_REGION is a two-letter country code for the
    # Google News edition.
    HOME_LOCATION: str = ""
    NEWS_REGION: str = "US"
    WEATHER_UNITS: str = "metric"  # metric or imperial

    # Browser TARS drives for browser_* tools: your own browser, over its
    # remote-debugging port, with your real profile and logins. Leave
    # BROWSER_EXECUTABLE empty (or pointing at a missing file) to fall back to a
    # separate Chromium window that TARS owns.
    BROWSER_EXECUTABLE: str = r"C:\Program Files\Samsung\Internet\Application\samsunginternet.exe"
    BROWSER_DEBUG_PORT: int = 9333

    # Spotify playback ("play X on Spotify"). The Client ID of your own app at
    # developer.spotify.com; see services/spotify.py. Empty: TARS only opens
    # Spotify's search results.
    SPOTIFY_CLIENT_ID: str = ""

    # Screen awareness: a local Ollama vision model. Kept loaded only briefly
    # so the GPU goes back to the main model (and games) afterwards.
    VISION_MODEL: str = "qwen3-vl:4b-instruct"
    VISION_KEEP_ALIVE: str = "2m"

    # Email and calendar (services/tools/mail.py). EMAIL_APP_PASSWORD is an
    # app password, never the account password.
    EMAIL_ADDRESS: str = ""
    EMAIL_APP_PASSWORD: str = ""
    EMAIL_IMAP_HOST: str = "imap.gmail.com"
    EMAIL_SMTP_HOST: str = "smtp.gmail.com"
    CALENDAR_ICS_URL: str = ""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

settings = Settings()
