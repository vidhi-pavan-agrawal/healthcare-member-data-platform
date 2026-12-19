from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env")

    database_url: str = "postgresql+psycopg://postgres:postgres@localhost:5432/healthcare_mdm"
    redis_url: str = "redis://localhost:6379/0"
    admin_api_key: str = "dev-admin-key"
    default_tenant_slug: str = "coastal-bend-aco"
    default_tenant_api_key: str = "dev-coastal-bend-key"
    ingest_chunk_size: int = 25
    data_dir: str = "../data"
    log_level: str = "INFO"
    environment: str = "development"
    run_bootstrap_on_startup: bool = True
    run_worker_inprocess: bool = True


settings = Settings()
