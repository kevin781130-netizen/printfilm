"""One-click Agent Service Token administration CLI (COMMERCIAL-SPRINT-1).

Local-admin tool for issuing/listing/revoking scoped tokens used by
``POST /api/agent/mcp``. The plaintext token is printed exactly once at
issuance (the DB only ever stores its SHA-256 hash) - save it securely
immediately; it cannot be recovered later, only re-issued.

Examples (run from the ``backend`` directory):

    python scripts/issue_agent_token.py issue --name dsh-local \\
        --scopes read,write --project-ids 1,2 --expires-in-days 90
    python scripts/issue_agent_token.py list
    python scripts/issue_agent_token.py revoke --token-id 3

``--rate-limit-per-min`` registers a dedicated per-token limiter bucket in
the *issuing* process only (see ``app.services.agent_token_admin`` honesty
note): persistent per-token rates require a future schema column, so this
CLI prints an explicit notice whenever the flag is used. Tokens issued
without it use the API server's global limiter.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Issue/list/revoke scoped AgentServiceTokens for /api/agent/mcp"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_issue = sub.add_parser("issue", help="Issue a new token (plaintext shown once)")
    p_issue.add_argument("--name", required=True, help="Token display name")
    p_issue.add_argument(
        "--scopes", default="read",
        help="Comma-separated scopes subset of read,write,generate (default: read)",
    )
    p_issue.add_argument(
        "--project-ids", required=True,
        help="Comma-separated drama_projects.id values this token may access",
    )
    p_issue.add_argument("--expires-in-days", type=int, default=None,
                         help="Expire after N days (default: never)")
    p_issue.add_argument("--rate-limit-per-min", type=int, default=None,
                         help="Optional dedicated per-minute request rate (runtime-only, see docs)")

    sub.add_parser("list", help="List tokens (never shows plaintext or hash)")

    p_revoke = sub.add_parser("revoke", help="Revoke a token by id (idempotent)")
    p_revoke.add_argument("--token-id", type=int, required=True)
    return parser


def _parse_scopes(raw: str) -> list[str]:
    return [part.strip() for part in str(raw).split(",") if part.strip()]


def _parse_project_ids(raw: str) -> list[int]:
    values: list[int] = []
    for part in str(raw).split(","):
        part = part.strip()
        if not part:
            continue
        try:
            values.append(int(part))
        except ValueError:
            raise ValueError(f"invalid project id: {part!r}") from None
    return values


async def run(argv: list[str] | None = None, *, database_url: str | None = None) -> int:
    """Execute one CLI command; returns a process exit code (0 ok, 2 usage/domain error)."""
    backend = Path(__file__).resolve().parents[1]
    if str(backend) not in sys.path:
        sys.path.insert(0, str(backend))

    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.database import AsyncSessionLocal, dispose_engine, init_db
    from app.services import agent_token_admin as admin

    args = build_parser().parse_args(argv)

    engine = create_async_engine(database_url, future=True) if database_url else None
    factory = async_sessionmaker(engine, expire_on_commit=False) if engine is not None else AsyncSessionLocal
    try:
        await init_db(engine_override=engine) if engine is not None else await init_db()
        async with factory() as db:
            if args.command == "issue":
                issued = await admin.issue_agent_token(
                    db,
                    args.name,
                    _parse_scopes(args.scopes),
                    _parse_project_ids(args.project_ids),
                    expires_in_days=args.expires_in_days,
                    rate_limit_per_min=args.rate_limit_per_min,
                )
                await db.commit()
                print(
                    f"Issued agent token id={issued.token_id} name={issued.name!r} "
                    f"scopes={','.join(issued.scopes)} projects={','.join(str(p) for p in issued.project_ids)} "
                    f"expires={issued.expires_at.isoformat() if issued.expires_at else 'never'}"
                )
                print("TOKEN (shown once - save it securely now, it cannot be recovered):")
                print(issued.plaintext)
                print(
                    "WARNING: treat this token like a password. Anyone holding it can call "
                    "/api/agent/mcp within the scopes/projects above until it expires or is revoked.",
                    file=sys.stderr,
                )
                if issued.rate_limit_per_min is not None:
                    print(
                        "NOTICE: --rate-limit-per-min is applied only by an in-process registry "
                        "(no persistent column yet); the API server falls back to its global "
                        "limiter for tokens it has not registered at runtime.",
                        file=sys.stderr,
                    )
                return 0
            if args.command == "list":
                rows = await admin.list_agent_tokens(db)
                if not rows:
                    print("(no agent tokens issued)")
                for row in rows:
                    status = "revoked" if row["revoked"] else "expired" if row["expired"] else "active"
                    rate = row["rate_limit_per_min"]
                    print(
                        f"id={row['id']} name={row['name']!r} scopes={','.join(row['scopes'])} "
                        f"projects={','.join(str(p) for p in row['project_ids'])} status={status} "
                        f"expires={row['expires_at'] or 'never'} "
                        f"rate_per_min={rate if rate is not None else 'global'} "
                        f"last_used={row['last_used_at'] or '-'}"
                    )
                return 0
            # revoke
            row = await admin.revoke_agent_token(db, args.token_id)
            await db.commit()
            print(f"Revoked agent token id={row.id} name={row.name!r}")
            return 0
    except (admin.AgentTokenAdminError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    finally:
        if engine is not None:
            await engine.dispose()
        else:
            await dispose_engine()


def main(argv: list[str] | None = None) -> int:
    backend = Path(__file__).resolve().parents[1]
    os.chdir(backend)
    if str(backend) not in sys.path:
        sys.path.insert(0, str(backend))
    try:
        return asyncio.run(run(argv))
    except Exception as exc:  # noqa: BLE001 - report type only, never credentials/DSN
        print(f"agent token CLI failed ({type(exc).__name__}); check database connection and retry",
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
