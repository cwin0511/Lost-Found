import argparse
from pathlib import Path
import secrets
import string
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlmodel import Session, select

from app.db import get_engine, init_db
from app.models import Location, User
from app.security import hash_password


def _gen_password(length: int = 16) -> str:
    upper = string.ascii_uppercase
    lower = string.ascii_lowercase
    digits = string.digits
    symbols = "!@#$%^&*-_=+"
    all_chars = upper + lower + digits + symbols
    chars = [
        secrets.choice(upper),
        secrets.choice(lower),
        secrets.choice(digits),
        secrets.choice(symbols),
    ] + [secrets.choice(all_chars) for _ in range(length - 4)]
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


def _seed_locations(session: Session) -> None:
    existing = session.exec(select(Location)).first()
    if existing is not None:
        return

    tree = {
        "圖書館": {"1F": ["服務台", "期刊區"], "2F": ["自習區", "電腦區"]},
        "學生餐廳": {"1F": ["用餐區"]},
        "體育館": {"1F": ["球場", "更衣室"]},
        "行政大樓": {"1F": ["失物招領櫃台"]},
    }
    for b_name, floors in tree.items():
        b = Location(name=b_name, level=1, parent_id=None)
        session.add(b)
        session.flush()
        for f_name, zones in floors.items():
            f = Location(name=f_name, level=2, parent_id=b.id)
            session.add(f)
            session.flush()
            for z_name in zones:
                session.add(Location(name=z_name, level=3, parent_id=f.id))
    session.commit()


def seed_demo(reset_passwords: bool = False) -> None:
    init_db()
    engine = get_engine()
    accounts_spec = [
        ("admin", "admin", "管理員"),
        ("owner", "owner", "失主 Demo"),
    ]
    created_lines: list[str] = []

    with Session(engine) as session:
        for username, role, display_name in accounts_spec:
            user = session.exec(select(User).where(User.username == username)).first()
            if user is None:
                pw = _gen_password(16)
                user = User(
                    username=username,
                    password_hash=hash_password(pw),
                    role=role,
                    display_name=display_name,
                    is_active=True,
                )
                session.add(user)
                created_lines.append(f"{username} ({role}): {pw}")
            elif reset_passwords:
                pw = _gen_password(16)
                user.password_hash = hash_password(pw)
                session.add(user)
                created_lines.append(f"{username} ({role}) [已重設]: {pw}")
        session.commit()
        _seed_locations(session)

    out_path = Path(__file__).resolve().parent.parent / "DEMO_ACCOUNTS.txt"
    if created_lines:
        content = "\n".join(created_lines) + "\n"
        out_path.write_text(content, encoding="utf-8")
        print("已建立／重設 DEMO 帳號（同步寫入 server/DEMO_ACCOUNTS.txt）：")
        print(content, end="")
    else:
        print("DEMO 帳號已存在，略過建立（使用 --reset-passwords 可重設密碼）。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--reset-passwords", action="store_true")
    args = parser.parse_args()
    seed_demo(reset_passwords=args.reset_passwords)
