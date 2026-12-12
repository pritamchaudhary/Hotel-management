import os
from dataclasses import dataclass
from pathlib import Path


def load_env():
    env_path = Path(__file__).parent / ".env"
    if env_path.exists():
        with open(env_path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, value = line.split("=", 1)
                    os.environ.setdefault(key.strip(), value.strip())


load_env()


@dataclass(frozen=True)
class Config:
    api_base_url: str = os.getenv(
        "HOTEL_API_BASE_URL", "https://ai-interview.azzurrohotels.com/api/hotel/v1"
    )
    api_key: str = os.getenv("HOTEL_API_KEY", "")
    max_requests_per_second: float = 4.5
    request_timeout: int = 15
    poll_interval_seconds: float = 1.5
    room_sync_interval_seconds: float = 10.0
    booking_sync_interval_seconds: float = 60.0
    hotel_day_start: int = 360   # 06:00
    hotel_day_end: int = 1320    # 22:00

    # Optional LLM configuration (deterministic fallback is always active)
    llm_provider: str = os.getenv("LLM_PROVIDER", "")  # "openai", "anthropic", "gemini"
    llm_api_key: str = os.getenv("LLM_API_KEY", "")
    llm_model: str = os.getenv("LLM_MODEL", "")
    llm_base_url: str = os.getenv("LLM_BASE_URL", "")


config = Config()
