from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    service_name: str = "event-gateway"
    host: str = "0.0.0.0"
    port: int = 8000
    database_url: str = "sqlite+aiosqlite:///./gateway.db"

    # Account Service
    account_service_url: str = "http://account-service:8001"
    account_service_timeout: float = 5.0

    # Circuit breaker
    cb_fail_max: int = 5          # open after 5 consecutive failures
    cb_reset_timeout: int = 30    # seconds before half-open attempt

    # Retry
    retry_attempts: int = 2
    retry_wait_min: float = 0.5
    retry_wait_max: float = 2.0

    class Config:
        env_prefix = "GATEWAY_"


settings = Settings()
