"""Activate the NOLOGIN application role with the configured password."""

import psycopg
from psycopg import sql
from sqlalchemy.engine import make_url

from backend.infrastructure.config import get_settings


def main() -> None:
    settings = get_settings()
    url = make_url(settings.database_url_sync).set(drivername="postgresql")
    password = settings.app_database_password.get_secret_value()

    with psycopg.connect(url.render_as_string(hide_password=False), autocommit=True) as conn:
        conn.execute(
            sql.SQL("ALTER ROLE {} WITH LOGIN PASSWORD {}").format(
                sql.Identifier(settings.app_database_user),
                sql.Literal(password),
            )
        )

    print(f"role {settings.app_database_user} activated for {url.database}")


if __name__ == "__main__":
    main()
