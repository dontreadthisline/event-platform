"""应用配置（pydantic-settings，环境变量前缀 EVT_）。"""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="EVT_", env_file=".env", env_file_encoding="utf-8")

    database_url: str = "postgresql://localhost:5432/eventplatform"
    db_pool_max: int = 10
    sweep_interval_s: float = 30.0
    outbox_interval_s: float = 2.0
