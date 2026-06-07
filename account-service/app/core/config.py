from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    service_name: str = "account-service"
    host: str = "0.0.0.0"
    port: int = 8001
    database_url: str = "sqlite+aiosqlite:///./account.db"

    class Config:
        env_prefix = "ACCOUNT_"


settings = Settings()
