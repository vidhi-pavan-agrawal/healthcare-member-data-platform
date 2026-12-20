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
    # Demo mode: admin endpoints (/v1/admin/*, /admin) require no auth at
    # all, and interactive API docs (/docs, /redoc, /openapi.json) stay
    # enabled. Set to false to require X-Admin-Key again (and consider also
    # disabling docs_url/redoc_url in main.py) for a non-demo deployment.
    admin_auth_required: bool = False
    # Keys the opaque client_ref sent to vendors (HMAC). Falls back to
    # admin_api_key so existing deployments keep stable refs without a new
    # env var; set EXPORT_REF_SECRET explicitly and never rotate it casually,
    # or previously exported client_refs stop matching.
    export_ref_secret: str = ""


settings = Settings()
