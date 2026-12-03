import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env", override=True)


def _get_bool(key: str, default: bool) -> bool:
    val = os.getenv(key)
    if val is None:
        return default
    return val.strip().lower() in ("1", "true", "yes", "on")


def _get_int(key: str, default: int) -> int:
    val = os.getenv(key)
    if val is None or not val.strip():
        return default
    return int(val)


# App
APP_NAME: str = os.getenv("APP_NAME", "HR Hub API")
APP_VERSION: str = os.getenv("APP_VERSION", "1.0.0")
DEBUG: bool = _get_bool("DEBUG", True)
FRONTEND_BASE_URL: str = os.getenv("FRONTEND_BASE_URL", "https://entrans-hr-hub-fullstasck.vercel.app")
CORS_ORIGINS: str = os.getenv("CORS_ORIGINS", "*")
cors_origins_list: list[str] = (
    ["*"]
    if CORS_ORIGINS.strip() == "*"
    else [origin.strip() for origin in CORS_ORIGINS.split(",") if origin.strip()]
)

# MongoDB
MONGODB_URI: str = os.getenv(
    "MONGODB_URI",
    "",
)
MONGODB_DB_NAME: str = os.getenv("MONGODB_DB_NAME", "hrhubmaster")
MONGODB_MASTER_DB: str = os.getenv("MONGODB_MASTER_DB", "hrhubmaster")
MONGODB_USER_DB_PREFIX: str = os.getenv("MONGODB_USER_DB_PREFIX", "hrhub")

# Security & JWT
SECRET_KEY: str = os.getenv("SECRET_KEY", "3f72e7090bf83ebaa08f5c7c094a20b6fb3a89584555b6748436dfb1793be0c8")
JWT_ALGORITHM: str = os.getenv("JWT_ALGORITHM", "HS256")
JWT_ISSUER: str = os.getenv("JWT_ISSUER", "hr-hub-backend")
ACCESS_TOKEN_EXPIRE_DAYS: int = _get_int("ACCESS_TOKEN_EXPIRE_DAYS", 14)
REFRESH_TOKEN_EXPIRE_DAYS: int = _get_int("REFRESH_TOKEN_EXPIRE_DAYS", 30)
ENABLE_CORS_CHECK: bool = _get_bool("ENABLE_CORS_CHECK", False)
ALLOWED_DOMAINS: str = os.getenv("ALLOWED_DOMAINS", "https://entrans-hr-hub-fullstasck.vercel.app")
allowed_domains_list: list[str] = [
    domain.strip().lower() for domain in ALLOWED_DOMAINS.split(",") if domain.strip()
]

# Google OAuth
GOOGLE_CLIENT_ID: str = os.getenv("GOOGLE_CLIENT_ID", "")
GOOGLE_CLIENT_SECRET: str = os.getenv("GOOGLE_CLIENT_SECRET", "")

# SMTP Email
SMTP_SERVER: str = os.getenv("SMTP_SERVER", "smtp.gmail.com")
SMTP_PORT: int = _get_int("SMTP_PORT", 587)
SMTP_USERNAME: str = os.getenv("SMTP_USERNAME", "")
SMTP_PASSWORD: str = os.getenv("SMTP_PASSWORD", "")
DEFAULT_FROM_EMAIL: str = os.getenv("DEFAULT_FROM_EMAIL", "")
