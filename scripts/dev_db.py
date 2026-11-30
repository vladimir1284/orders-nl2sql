"""Start an embedded PostgreSQL (via pgserver) for local development without Docker.

Prints the DATABASE_URL / READER_DATABASE_URL to put in .env.
The server keeps running in the background after this script exits;
data lives in ./.pgdata (git-ignored).
"""

from pathlib import Path

import pgserver

DATA_DIR = Path(__file__).resolve().parent.parent / ".pgdata"


def main() -> None:
    server = pgserver.get_server(str(DATA_DIR), cleanup_mode=None)
    exists = server.psql("SELECT 1 FROM pg_database WHERE datname = 'orders';")
    if "(1 row)" not in exists:
        server.psql("CREATE DATABASE orders;")
    host = DATA_DIR
    print(f"DATABASE_URL=postgresql://postgres@/orders?host={host}")
    print(f"READER_DATABASE_URL=postgresql://nl_reader:nl_reader@/orders?host={host}")


if __name__ == "__main__":
    main()
