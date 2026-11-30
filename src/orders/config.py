from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql://postgres:postgres@localhost:5432/orders"
    reader_database_url: str = "postgresql://nl_reader:nl_reader@localhost:5432/orders"
    deepseek_api_key: str = ""
    llm_base_url: str = "https://api.deepseek.com"
    llm_model: str = "deepseek-chat"
    llm_timeout_seconds: float = 30.0
    max_rows: int = 500


@lru_cache
def get_settings() -> Settings:
    return Settings()
