
from sqlalchemy import text

from app.database.session import SessionLocal


def test_database_session():
    db = SessionLocal()

    try:
        result = db.execute(text("SELECT DATABASE()"))
        database_name = result.scalar()

        print("Session created successfully!")
        print("Connected database:", database_name)

    finally:
        db.close()
        print("Database session closed!")


if __name__ == "__main__":
    test_database_session()
