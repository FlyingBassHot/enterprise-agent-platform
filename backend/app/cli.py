"""Skill Manager CLI.

Usage (from ``backend/`` or inside the backend container)::

    python -m app.cli skills list
    python -m app.cli skills preview ./my-skill
    python -m app.cli skills add ./my-skill --scope public --enable
    python -m app.cli skills add https://github.com/user/repo --select document-parser
    python -m app.cli skills update document-parser
    python -m app.cli skills rollback document-parser 2
    python -m app.cli skills bind exam-coach document-parser --version 2
    python -m app.cli skills unbind exam-coach document-parser
    python -m app.cli skills migrate

The CLI acts as a local system operator: it requires filesystem/DB access and
does not bypass server-side permission checks performed by services.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from typing import Any

from app.infrastructure.database.session import get_engine, get_session_factory, init_db
from app.modules.skill.installer import SkillInstaller, SkillStore, system_actor
from app.modules.skill.legacy import SkillMigration
from app.modules.skill.service import SkillService


def _print(value: Any) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2, default=str))


async def _run(args: argparse.Namespace) -> int:
    await init_db()
    actor = system_actor()
    async with get_session_factory()() as db:
        service = SkillService(db)
        if args.command == "list":
            skills = await service.list_skills(actor)
            _print([skill.model_dump(mode="json") for skill in skills])
        elif args.command == "preview":
            _print(await service.preview(args.source, actor, select=args.select, scope_id=args.scope))
        elif args.command == "add":
            results = await service.install(
                args.source,
                actor,
                scope_id=args.scope,
                enable=args.enable,
                bind_agents=args.bind or [],
                select=args.select,
            )
            _print([skill.model_dump(mode="json") for skill in results])
        elif args.command == "update":
            _print((await service.update(args.skill, actor)).model_dump(mode="json"))
        elif args.command == "rollback":
            _print(
                (
                    await service.rollback(args.skill, args.version, actor)
                ).model_dump(mode="json")
            )
        elif args.command == "bind":
            binding = await service.bind(
                args.agent, args.skill, actor, version=args.version
            )
            _print(await service.binding_out(binding))
        elif args.command == "unbind":
            await service.unbind(args.agent, args.skill, actor)
            _print({"unbound": True})
        elif args.command == "bindings":
            _print(await service.list_bindings(args.agent, actor))
        elif args.command == "sync":
            _print([skill.model_dump(mode="json") for skill in await service.sync(actor)])
        elif args.command == "seed":
            installer = SkillInstaller(db, store=SkillStore())
            results = await installer.seed_builtin(actor=actor, restore_uninstalled=True)
            _print(
                [
                    {
                        "name": result.skill.name,
                        "version": result.version.version if result.version else None,
                        "changed": result.changed,
                    }
                    for result in results
                ]
            )
        elif args.command == "migrate":
            migration = SkillMigration(db, store=service.store)
            _print(await migration.run(actor=actor, backup=not args.no_backup))
        else:  # pragma: no cover - argparse enforces choices
            raise SystemExit(f"Unknown command: {args.command}")
    await get_engine().dispose()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="group", required=True)
    skills = sub.add_parser("skills", help="manage the unified skill repository")
    actions = skills.add_subparsers(dest="command", required=True)

    actions.add_parser("list", help="list registered skills")

    preview = actions.add_parser("preview", help="validate a package without installing")
    preview.add_argument("source")
    preview.add_argument("--select", action="append")
    preview.add_argument("--scope", default="public")

    add = actions.add_parser("add", help="install a local directory, archive or GitHub repo")
    add.add_argument("source")
    add.add_argument("--scope", default="public")
    add.add_argument("--enable", action="store_true")
    add.add_argument("--select", action="append")
    add.add_argument("--bind", action="append", metavar="AGENT")

    update = actions.add_parser("update", help="re-import the recorded source as a new version")
    update.add_argument("skill")

    rollback = actions.add_parser("rollback", help="point a skill at an existing version")
    rollback.add_argument("skill")
    rollback.add_argument("version", type=int)

    bind = actions.add_parser("bind", help="authorize an Agent to use a skill")
    bind.add_argument("agent")
    bind.add_argument("skill")
    bind.add_argument("--version", type=int)

    unbind = actions.add_parser("unbind", help="remove an Agent authorization")
    unbind.add_argument("agent")
    unbind.add_argument("skill")

    bindings = actions.add_parser("bindings", help="list an Agent's skill authorizations")
    bindings.add_argument("agent")

    actions.add_parser("sync", help="seed builtin skills or import the legacy scan root")
    actions.add_parser("seed", help="seed builtin_skills packages")
    migrate = actions.add_parser("migrate", help="migrate legacy rows/files into the managed root")
    migrate.add_argument("--no-backup", action="store_true")
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        return asyncio.run(_run(args))
    except Exception as exc:  # noqa: BLE001 - CLI reports the service error verbatim
        print(f"error: {exc}", flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
