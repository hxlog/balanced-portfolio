"""Safe, explicit migration runner for an isolated next-generation database.

Unlike ``scripts/apply_migration.py`` this never defaults to a database or host.
It refuses the legacy production database names and requires ``--apply`` before
executing anything. Run the target with PG* environment variables pointing at
the isolated `bp_next` instance.
"""

from __future__ import annotations

import argparse
import pathlib
import sys

import psycopg

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bp_ingest.config import load_config

FORBIDDEN_DATABASES = {
    "postgres",
    "balanced_portfolio",
    "bp_mig_test",
    "template0",
    "template1",
}
DEFAULT_FILES = [
    "ddl/88_governance_publication.sql",
    "ddl/89_timescale_large_tables.sql",
]


def main() -> int:
    parser = argparse.ArgumentParser(description="Apply additive migrations to an isolated bp_next database.")
    parser.add_argument("--target", required=True, help="explicit target database name (e.g. bp_next)")
    parser.add_argument("--files", nargs="*", default=DEFAULT_FILES, help="SQL files to apply")
    parser.add_argument("--apply", action="store_true", help="execute SQL; without this only prints the plan")
    args = parser.parse_args()

    target = args.target.strip()
    if target.lower() in FORBIDDEN_DATABASES:
        print(f"refusing forbidden target database {target!r}", file=sys.stderr)
        return 2
    cfg = load_config()
    if cfg.db.dbname != target:
        print(
            f"target mismatch: --target {target!r} but PGDATABASE is {cfg.db.dbname!r}",
            file=sys.stderr,
        )
        return 2

    root = ROOT
    files = [pathlib.Path(p) if pathlib.Path(p).is_absolute() else root / p for p in args.files]
    for path in files:
        if not path.is_file():
            print(f"missing migration file: {path}", file=sys.stderr)
            return 2

    print(f"target={cfg.db.safe_repr()} files={[p.name for p in files]}")
    if not args.apply:
        print("dry-run: add --apply to execute")
        return 0

    with psycopg.connect(cfg.db.conninfo(), autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT current_database()")
            actual = cur.fetchone()[0]
            if actual != target:
                raise RuntimeError(f"connected database {actual!r} != {target!r}")
            cur.execute("SET lock_timeout = '5s'")
            cur.execute("SET statement_timeout = 0")

        for path in files:
            sql = path.read_text(encoding="utf-8")
            print(f"applying {path.relative_to(root)} ({len(sql)} bytes)")
            with psycopg.ClientCursor(conn) as cur:
                cur.execute(sql)
            print(f"ok {path.name}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
