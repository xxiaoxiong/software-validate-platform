from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from sqlalchemy import select

from app.db import SessionLocal
from app.models import Project, ProjectMember, User
from app.security import hash_password


def cmd_init_db(_args: argparse.Namespace) -> int:
    backend_dir = Path(__file__).resolve().parents[1]
    result = subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=backend_dir)
    return result.returncode


def cmd_create_admin(args: argparse.Namespace) -> int:
    if args.password_stdin:
        args.password = sys.stdin.readline().rstrip("\r\n")
    if len(args.password) < 10:
        print("密码至少 10 位")
        return 2
    with SessionLocal() as session:
        if session.scalar(select(User).where(User.username == args.username)):
            print(f"用户 {args.username} 已存在")
            return 1
        user = User(
            username=args.username,
            display_name=args.username,
            role="admin",
            password_hash=hash_password(args.password),
        )
        session.add(user)
        session.commit()
        print(f"管理员 {args.username} 已创建 (id={user.id})")
    return 0


def cmd_create_project(args: argparse.Namespace) -> int:
    with SessionLocal() as session:
        if session.scalar(select(Project).where(Project.key == args.key)):
            print("项目标识已存在")
            return 1
        admin = session.scalar(select(User).where(User.role == "admin").order_by(User.id))
        project = Project(key=args.key, name=args.name, description=args.description, created_by=admin.id if admin else None)
        session.add(project)
        session.flush()
        if admin is not None:
            session.add(ProjectMember(project_id=project.id, user_id=admin.id, role="engineer"))
        session.commit()
        print(f"项目 {args.key} 已创建 (id={project.id})")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="vvp", description="平台管理命令")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init-db", help="执行数据库迁移")
    p_init.set_defaults(func=cmd_init_db)

    p_admin = sub.add_parser("create-admin", help="创建管理员")
    p_admin.add_argument("--username", required=True)
    passwords = p_admin.add_mutually_exclusive_group(required=True)
    passwords.add_argument("--password")
    passwords.add_argument("--password-stdin", action="store_true")
    p_admin.set_defaults(func=cmd_create_admin)

    p_project = sub.add_parser("create-project", help="创建项目")
    p_project.add_argument("--key", required=True)
    p_project.add_argument("--name", required=True)
    p_project.add_argument("--description", default="")
    p_project.set_defaults(func=cmd_create_project)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
