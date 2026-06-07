"""
Configuration initiale MySQL pour Smart Recloser.
Usage : python setup_mysql.py
"""
import getpass
import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
DB_ENV = os.path.join(BASE, "db.env")
SCHEMA = os.path.join(BASE, "schema.sql")


def write_db_env(host, port, user, password, database):
    content = f"""MYSQL_HOST={host}
MYSQL_PORT={port}
MYSQL_USER={user}
MYSQL_PASSWORD="{password}"
MYSQL_DATABASE={database}
"""
    with open(DB_ENV, "w", encoding="utf-8") as f:
        f.write(content)
    print(f"Fichier cree : {DB_ENV}")


def run_sql(root_password, sql, database=None):
    import pymysql

    conn = pymysql.connect(
        host="127.0.0.1",
        user="root",
        password=root_password,
        database=database,
        charset="utf8mb4",
        autocommit=True,
    )
    try:
        with conn.cursor() as cur:
            for stmt in sql.split(";"):
                stmt = stmt.strip()
                if not stmt or stmt.upper().startswith("USE "):
                    continue
                cur.execute(stmt)
    finally:
        conn.close()


def main(root_password=None, app_password=None):
    print("=== Smart Recloser — configuration MySQL ===\n")

    if not root_password:
        root_password = getpass.getpass("Mot de passe MySQL root : ")

    app_user = "smart_recloser"
    if app_password is None:
        app_password = getpass.getpass(
            f"Mot de passe pour l'utilisateur '{app_user}' (Entree = meme que root) : "
        )
    if not app_password:
        app_password = root_password

    bootstrap = """
    CREATE DATABASE IF NOT EXISTS smart_recloser
      CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
    CREATE USER IF NOT EXISTS 'smart_recloser'@'localhost' IDENTIFIED BY '{pwd}';
    CREATE USER IF NOT EXISTS 'smart_recloser'@'%' IDENTIFIED BY '{pwd}';
    GRANT ALL ON smart_recloser.* TO 'smart_recloser'@'localhost';
    GRANT ALL ON smart_recloser.* TO 'smart_recloser'@'%';
    FLUSH PRIVILEGES;
    """.format(pwd=app_password.replace("'", "''"))

    print("Creation base et utilisateur...")
    run_sql(root_password, bootstrap)

    write_db_env("127.0.0.1", 3306, app_user, app_password, "smart_recloser")

    print("Creation des tables...")
    from database import init_schema
    from config_store import seed_defaults
    from migrate_sqlite import migrate_config_json, migrate_sqlite

    init_schema()
    seed_defaults()
    migrate_config_json()
    migrate_sqlite()

    print("\nTermine.")
    print("Lancez le serveur : python app.py")
    print("Puis ouvrez : http://127.0.0.1:5000")


if __name__ == "__main__":
    try:
        import pymysql  # noqa: F401
    except ImportError:
        print("Installez pymysql : python -m pip install pymysql")
        sys.exit(1)

    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--root-password")
    parser.add_argument("--app-password")
    args = parser.parse_args()
    main(root_password=args.root_password, app_password=args.app_password)
