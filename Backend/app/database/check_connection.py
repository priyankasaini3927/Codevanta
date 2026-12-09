from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.database.connection import engine


def check_database_connection() -> None:
    try:
        with engine.connect() as connection:
            result = connection.execute(text("SELECT VERSION()"))
            version = result.scalar()

            print("Database connection successful!")
            print("MySQL Version:", version)

    except SQLAlchemyError as error:
        print("Database connection failed!")
        print("Error type:", type(error).__name__)


if __name__ == "__main__":
    check_database_connection()
