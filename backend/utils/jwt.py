from datetime import datetime, timedelta, timezone
from typing import Optional
from uuid import UUID, uuid4

import jwt
from jwt import InvalidTokenError

from settings import config


def create_access_token(data: dict, expires_delta: Optional[timedelta] = None) -> str:
    """Создание JWT access-токена."""
    to_encode = data.copy()
    expire = (
        datetime.now(timezone.utc) + expires_delta
        if expires_delta
        else datetime.now(timezone.utc) + timedelta(minutes=config.ACCESS_TOKEN_EXPIRE_MINUTES)
    )

    to_encode.pop("type", None)
    to_encode.update({"exp": expire, "type": "access"})
    return jwt.encode(to_encode, config.SECRET_KEY, algorithm=config.ALGORITHM)


def create_refresh_token(data: dict) -> str:
    """Создание JWT refresh-токена."""
    to_encode = data.copy()
    expire = datetime.now(timezone.utc) + timedelta(days=config.REFRESH_TOKEN_EXPIRE_DAYS)
    to_encode.update({"exp": expire, "type": "refresh"})
    return jwt.encode(to_encode, config.SECRET_KEY, algorithm=config.ALGORITHM)


def verify_token(token: str) -> Optional[dict]:
    """Верификация JWT токена."""
    try:
        return jwt.decode(token, config.SECRET_KEY, algorithms=[config.ALGORITHM])
    except InvalidTokenError:
        return None

DEMO_AUDIENCE = "wb-insight-demo"
DEMO_PURPOSE = "showcase_demo"
DEMO_TTL_SECONDS = 1800


def create_demo_token(user_id: UUID) -> str:
    """Выпускает короткий токен витрины, не являющийся access или refresh."""
    issued_at = int(datetime.now(timezone.utc).timestamp())
    claims = {
        "sub": str(user_id),
        "aud": DEMO_AUDIENCE,
        "purpose": DEMO_PURPOSE,
        "type": "demo",
        "jti": str(uuid4()),
        "iat": issued_at,
        "exp": issued_at + DEMO_TTL_SECONDS,
    }
    return jwt.encode(claims, config.SECRET_KEY, algorithm=config.ALGORITHM)


def verify_demo_token(token: str) -> Optional[dict]:
    """Принимает только подписанный токен отдельного назначения."""
    try:
        claims = jwt.decode(
            token,
            config.SECRET_KEY,
            algorithms=[config.ALGORITHM],
            audience=DEMO_AUDIENCE,
            options={
                "require": ["sub", "aud", "purpose", "type", "jti", "iat", "exp"],
                "strict_aud": True,
            },
        )
        if (
            claims["type"] != "demo"
            or claims["purpose"] != DEMO_PURPOSE
            or type(claims["iat"]) is not int
            or type(claims["exp"]) is not int
            or claims["exp"] - claims["iat"] != DEMO_TTL_SECONDS
        ):
            return None
        UUID(claims["sub"])
        UUID(claims["jti"])
        return claims
    except (InvalidTokenError, ValueError, TypeError, AttributeError):
        return None
