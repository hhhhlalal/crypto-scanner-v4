"""Sinh docs/SQLITE_TABLES.md: mọi bảng SQLite, nơi định nghĩa và các cột.

Chạy:
    python scripts/schema_map.py          ghi lại tài liệu
    python scripts/schema_map.py --check  báo lỗi nếu tài liệu đã cũ

Cột lấy từ một LearningStore mới trên cơ sở dữ liệu tạm, nên đã gồm các cột thêm
bằng migration. Bảng chỉ được tạo khi một mô-đun chạy lần đầu thì lấy từ câu
CREATE TABLE trong mã. Không đọc hay sửa data/learning.db.
"""

from __future__ import annotations

import argparse
import ast
import re
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "docs" / "SQLITE_TABLES.md"
SKIP_PARTS = {".agents", ".git", "tests", "deploy", "third_party", "__pycache__", "scripts"}
CREATE = re.compile(r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*\(", re.I)
# Tệp ngoài learning.db. Tất cả bảng khác nằm trong LEARNING_DB_PATH.
SEPARATE_DATABASES = {
    "learning/paper_lab/registry.py": "sổ đăng ký kỳ PAPER riêng",
    "learning/capture/paper_observer.py": "nhật ký PAPER riêng hoặc tệp L2",
    "learning/training/model_bundles.py": "`<ECONOMIC_ACTIVE_FILL_MODEL_PATH>.registry.sqlite3`",
    "ai/memory/trade_memory.py": "chỉ trong bộ nhớ, trừ khi truyền `db_path`",
}


def _statements(text: str):
    for match in CREATE.finditer(text):
        depth, end = 0, None
        for index in range(match.end() - 1, len(text)):
            if text[index] == "(":
                depth += 1
            elif text[index] == ")":
                depth -= 1
                if depth == 0:
                    end = index + 1
                    break
        if end is not None:
            yield match.group(1), text[match.start():end]


def static_definitions() -> dict[str, dict[str, str]]:
    """{table: {owner file: CREATE statement}} from string constants in the code."""
    found: dict[str, dict[str, str]] = {}
    for path in sorted(ROOT.rglob("*.py")):
        relative = path.relative_to(ROOT)
        if SKIP_PARTS.intersection(relative.parts):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and "CREATE" in node.value.upper():
                for table, statement in _statements(node.value):
                    found.setdefault(table, {})[relative.as_posix()] = statement
    return found


def _columns(conn: sqlite3.Connection, table: str) -> list[tuple[str, str, bool]]:
    rows = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
    return [(row[1], row[2] or "", bool(row[5])) for row in rows]


def store_tables() -> dict[str, list[tuple[str, str, bool]]]:
    sys.path.insert(0, str(ROOT))
    from learning.store import LearningStore

    with tempfile.TemporaryDirectory(prefix="schema-map-") as folder:
        path = Path(folder) / "learning.db"
        LearningStore(str(path))
        with closing(sqlite3.connect(path)) as conn:
            names = [row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
            return {name: _columns(conn, name) for name in names}


def static_columns(statement: str, table: str) -> list[tuple[str, str, bool]]:
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute(statement)
        return _columns(conn, table)


def conflicts(definitions: dict[str, dict[str, str]]) -> list[str]:
    """Tables defined in more than one file with different columns."""
    problems = []
    for table, owners in sorted(definitions.items()):
        shapes = {owner: static_columns(sql, table) for owner, sql in owners.items()}
        if len({tuple(shape) for shape in shapes.values()}) > 1:
            problems.append(f"{table}: {', '.join(sorted(shapes))}")
    return problems


def render() -> str:
    definitions = static_definitions()
    created = store_tables()
    lines = [
        "# Bảng SQLite",
        "",
        "Tệp này do [schema_map.py](../scripts/schema_map.py) sinh ra. Đừng sửa tay. Sau khi",
        "thêm hoặc đổi bảng, chạy `python scripts/schema_map.py` rồi commit kết quả.",
        "",
        "Mọi bảng nằm trong `LEARNING_DB_PATH` (mặc định `data/learning.db`), trừ những bảng",
        "ghi rõ tệp riêng. **Lúc tạo** cho biết bảng có ngay khi mở `LearningStore`, hay chỉ",
        "xuất hiện khi mô-đun định nghĩa nó chạy lần đầu. Khóa chính được in đậm.",
        "",
        "| Bảng | Định nghĩa ở | Lúc tạo | Tệp | Số cột |",
        "| --- | --- | --- | --- | --- |",
    ]
    details = []
    for table in sorted(set(definitions) | set(created)):
        owners = sorted(definitions.get(table, {}))
        where = " · ".join(f"[{owner}](../{owner})" for owner in owners) or "migration"
        database = next((SEPARATE_DATABASES[o] for o in owners if o in SEPARATE_DATABASES), "learning.db")
        if table in created:
            columns, moment = created[table], "LearningStore"
        else:
            columns = static_columns(definitions[table][owners[0]], table)
            moment = "lần chạy đầu"
        lines.append(f"| [`{table}`](#{table}) | {where} | {moment} | {database} | {len(columns)} |")
        cells = ", ".join(f"**`{name}`**" if key else f"`{name}`" for name, _type, key in columns)
        details += [f"### {table}", "", cells, ""]
    return "\n".join(lines + ["", "## Cột", ""] + details).rstrip() + "\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="chỉ kiểm tra, không ghi tệp")
    args = parser.parse_args(argv)
    problems = conflicts(static_definitions())
    if problems:
        print("Bảng được định nghĩa khác nhau ở nhiều nơi:", *problems, sep="\n  ")
        return 1
    text = render()
    if args.check:
        current = OUTPUT.read_text(encoding="utf-8") if OUTPUT.exists() else ""
        if current != text:
            print(f"{OUTPUT.relative_to(ROOT)} đã cũ. Chạy: python scripts/schema_map.py")
            return 1
        print("Tài liệu bảng SQLite khớp với mã.")
        return 0
    OUTPUT.write_text(text, encoding="utf-8")
    print(f"Đã ghi {OUTPUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
