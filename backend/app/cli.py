"""Gestão do administrador pela linha de comando (dentro do container ou do venv).

    python -m app.cli create-admin --username pedro
    python -m app.cli reset-password --username pedro
    python -m app.cli revoke-sessions --username pedro
"""

import argparse
import asyncio
import getpass
import sys
from datetime import UTC, datetime

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import select, update

from app.core.security import hash_password
from app.database.models import AuthSession, User
from app.database.session import dispose_db, init_db, sessionmaker
from app.schemas.auth import Username
from app.services import audit

MIN_PASSWORD = 12
ACTOR = "cli"  # quem rodou o comando já é root no host; o log registra que veio do CLI


class CliError(Exception):
    """Recusa do comando: vira entrada de auditoria com success=False."""


def _read_password() -> str:
    first = getpass.getpass("Senha (mín. 12 caracteres): ")
    if len(first) < MIN_PASSWORD:
        raise CliError("senha curta demais")
    if getpass.getpass("Repita a senha: ") != first:
        raise CliError("as senhas não conferem")
    return first


async def _revoke_sessions(db, user_id: int) -> int:
    result = await db.execute(
        update(AuthSession).where(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None))
        .values(revoked_at=datetime.now(UTC))
    )
    return result.rowcount or 0


async def _apply(db, args: argparse.Namespace) -> tuple[str, dict]:
    """Executa o comando. Devolve a mensagem para o terminal e o detalhe auditado."""
    user = (await db.execute(select(User).where(User.username == args.username))).scalar_one_or_none()

    if args.command == "create-admin":
        if (await db.execute(select(User).where(User.role == "admin"))).first():
            raise CliError("já existe um administrador; use reset-password")
        db.add(User(username=args.username, password_hash=hash_password(_read_password()), role="admin"))
        return f"administrador '{args.username}' criado", {}

    if user is None:
        raise CliError("usuário não encontrado")

    if args.command == "reset-password":
        user.password_hash = hash_password(_read_password())
        user.failed_logins = 0
        user.locked_until = None
        revoked = await _revoke_sessions(db, user.id)
        return f"senha trocada e {revoked} sessão(ões) encerrada(s)", {"sessions_revoked": revoked}

    revoked = await _revoke_sessions(db, user.id)
    return f"{revoked} sessão(ões) encerrada(s)", {"sessions_revoked": revoked}


async def _run(args: argparse.Namespace) -> int:
    await init_db()
    action = "cli." + args.command.replace("-", "_")
    try:
        async with sessionmaker()() as db:
            try:
                message, detail = await _apply(db, args)
            except CliError as exc:
                # nada do comando é gravado; só a recusa vai para a auditoria
                await db.rollback()
                await audit.record(db, actor=ACTOR, action=action, target=args.username,
                                   success=False, detail={"reason": str(exc)})
                print(f"erro: {exc}", file=sys.stderr)
                return 1
            await audit.record(db, actor=ACTOR, action=action, target=args.username,
                               success=True, detail=detail or None, commit=False)
            await db.commit()  # mudança e auditoria na mesma transação
            print(message)
            return 0
    finally:
        await dispose_db()


def main() -> None:
    parser = argparse.ArgumentParser(prog="koi-cli")
    parser.add_argument("command", choices=["create-admin", "reset-password", "revoke-sessions"])
    parser.add_argument("--username", required=True)
    args = parser.parse_args()
    try:
        TypeAdapter(Username).validate_python(args.username)
    except ValidationError:
        sys.exit("username inválido: use a-z, 0-9, _ ou -, até 32 caracteres")
    sys.exit(asyncio.run(_run(args)))


if __name__ == "__main__":
    main()
