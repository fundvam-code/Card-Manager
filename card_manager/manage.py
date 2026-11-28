import argparse
from getpass import getpass

from sqlalchemy import insert
from sqlalchemy.exc import IntegrityError

from card_manager.db import database_engine
from card_manager.models import ROLES, users
from card_manager.security import hash_password, normalize_username


def main():
    parser = argparse.ArgumentParser(description="Создание учётной записи Card Manager")
    parser.add_argument("username")
    parser.add_argument("role", choices=ROLES)
    args = parser.parse_args()

    try:
        username = normalize_username(args.username)
    except ValueError as exc:
        parser.error(str(exc))
    password = getpass("Пароль: ")
    if not 12 <= len(password) <= 256:
        parser.error("Пароль должен содержать от 12 до 256 символов")
    if getpass("Повторите пароль: ") != password:
        parser.error("Пароли не совпадают")

    password_hash = hash_password(password)
    engine = database_engine()
    try:
        with engine.begin() as connection:
            connection.execute(
                insert(users).values(
                    username=username, role=args.role, active=True, password_hash=password_hash
                )
            )
    except IntegrityError:
        parser.error("Учётная запись с таким именем уже существует")
    finally:
        engine.dispose()
    print(f"Учётная запись {username} создана.")


if __name__ == "__main__":
    main()
