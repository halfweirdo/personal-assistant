#!/usr/bin/env python3
"""个人助手记忆索引维护（只读正本，写派生索引）。

用法：
  /usr/bin/python3 系统维护/脚本/记忆索引.py build
  /usr/bin/python3 系统维护/脚本/记忆索引.py stats
  /usr/bin/python3 系统维护/脚本/记忆索引.py search "关键词"

说明：
  - 正本仍是 用户/记忆/、用户/决策/ 下的 Markdown/YAML；本脚本只建可重建的 SQLite 派生索引。
  - 默认数据库在 ~/Library/Application Support/个人助手/记忆索引.db，不进入 iCloud 同步目录，也不进 Git。
  - 依赖：PyYAML、Jieba；缺失时直接失败，不自动安装、不切换解释器。
  - L3 记录不写入 FTS5；旧格式记录缺少 记录编号 时跳过并提示，不改写正本。
"""

import argparse
import hashlib
import os
import re
import sqlite3
import sys

try:
    import yaml
except ImportError:
    print("缺少 PyYAML：请用固定解释器安装后再运行。")
    sys.exit(2)

try:
    import jieba
except ImportError:
    print("缺少 Jieba：请先安装后再运行；脚本不会自动安装。")
    sys.exit(2)

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPT_DIR)
import check  # noqa: E402  复用字段、枚举和文件遍历规则

APP_DIR = os.path.expanduser("~/Library/Application Support/个人助手")
DEFAULT_DB = os.path.join(APP_DIR, "记忆索引.db")
MEMORY_DIRS = ("用户/记忆", "用户/决策")

REQUIRED_FIELDS = (
    "记录编号", "数据结构版本", "记录修订号", "主要归属类型",
    "主要内容类型", "保存层级", "数据等级", "适用范围类型",
    "信息性质", "核验结论", "信息有效状态", "来源",
    "创建日期", "更新日期",
)


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def body_text(text):
    match = re.match(r"^---\n.*?\n---\n", text, re.S)
    return text[match.end():] if match else text


def first_heading(text):
    match = re.search(r"^#\s+(.+)$", text, re.M)
    return match.group(1).strip() if match else ""


def tokenize(text):
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return ""
    return " ".join(token.strip() for token in jieba.cut(text) if token.strip())


def load_records():
    errors, _, _ = check.check_memory()
    if errors:
        print("记忆正本校验失败，停止建索引：")
        for error in errors:
            print("  E %s" % error)
        return None

    records = []
    skipped_legacy = []
    for path in check.iter_md(MEMORY_DIRS, skip_history=True, skip_readonly=True):
        data, text, err = check.parse_front(path)
        if err:
            print("读取失败：%s：%s" % (check.rel(path), err))
            return None
        record_id = check.as_text(data.get("记录编号"))
        if not record_id:
            skipped_legacy.append(check.rel(path))
            continue
        missing = [key for key in REQUIRED_FIELDS if data.get(key) is None or check.as_text(data.get(key)) == ""]
        if missing:
            print("记录缺少字段：%s：%s" % (check.rel(path), "、".join(missing)))
            return None

        aliases = data.get("检索别名") or []
        if isinstance(aliases, str):
            aliases = [aliases]
        aliases_text = " ".join(check.as_text(item) for item in aliases if check.as_text(item))

        body = body_text(text)
        records.append({
            "记录编号": record_id,
            "正本相对路径": check.rel(path),
            "内容校验值": sha256_file(path),
            "数据结构版本": int(data.get("数据结构版本")),
            "主要归属类型": check.as_text(data.get("主要归属类型")),
            "主要归属编号": check.as_text(data.get("主要归属编号")),
            "主要内容类型": check.as_text(data.get("主要内容类型")),
            "保存层级": check.as_text(data.get("保存层级")),
            "数据等级": check.as_text(data.get("数据等级")),
            "适用范围类型": check.as_text(data.get("适用范围类型")),
            "范围对象编号": check.as_text(data.get("范围对象编号")),
            "信息性质": check.as_text(data.get("信息性质")),
            "核验结论": check.as_text(data.get("核验结论")),
            "信息有效状态": check.as_text(data.get("信息有效状态")),
            "记录管理状态": check.as_text(data.get("记录管理状态")) or "正常",
            "创建日期": check.as_text(data.get("创建日期")),
            "更新日期": check.as_text(data.get("更新日期")),
            "标题": first_heading(body),
            "别名": aliases_text,
            "正文": body,
            "关联关系": data.get("关联关系") or [],
        })
    return records, skipped_legacy


def build(db_path):
    loaded = load_records()
    if loaded is None:
        return 1
    records, skipped_legacy = loaded

    ids = [record["记录编号"] for record in records]
    duplicates = sorted({item for item in ids if ids.count(item) > 1})
    if duplicates:
        print("记录编号重复，停止建索引：%s" % "、".join(duplicates))
        return 1

    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    tmp_path = db_path + ".tmp"
    if os.path.exists(tmp_path):
        os.remove(tmp_path)

    try:
        connection = sqlite3.connect(tmp_path)
        cursor = connection.cursor()
        cursor.execute("PRAGMA user_version = 1")
        cursor.execute("""
            CREATE TABLE 记忆索引 (
                记录编号 TEXT PRIMARY KEY,
                正本相对路径 TEXT NOT NULL UNIQUE,
                内容校验值 TEXT NOT NULL,
                数据结构版本 INTEGER NOT NULL,
                主要归属类型 TEXT NOT NULL,
                主要归属编号 TEXT NOT NULL DEFAULT '',
                主要内容类型 TEXT NOT NULL,
                保存层级 TEXT NOT NULL,
                数据等级 TEXT NOT NULL,
                适用范围类型 TEXT NOT NULL,
                范围对象编号 TEXT NOT NULL DEFAULT '',
                信息性质 TEXT NOT NULL,
                核验结论 TEXT NOT NULL,
                信息有效状态 TEXT NOT NULL,
                记录管理状态 TEXT NOT NULL,
                创建日期 TEXT NOT NULL,
                更新日期 TEXT NOT NULL
            )
        """)
        cursor.execute("""
            CREATE TABLE 关系索引 (
                来源记录编号 TEXT NOT NULL,
                关系类型 TEXT NOT NULL,
                目标对象类型 TEXT NOT NULL,
                目标对象编号 TEXT NOT NULL,
                PRIMARY KEY (来源记录编号, 关系类型, 目标对象类型, 目标对象编号)
            )
        """)
        cursor.execute("CREATE INDEX idx_关系_目标 ON 关系索引(目标对象类型, 目标对象编号)")
        cursor.execute("""
            CREATE VIRTUAL TABLE 记忆全文 USING fts5(
                记录编号 UNINDEXED,
                标题词项,
                别名词项,
                正文词项,
                tokenize='unicode61'
            )
        """)

        relation_count = 0
        fts_count = 0
        l3_skipped = 0
        for record in records:
            cursor.execute("""
                INSERT INTO 记忆索引 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                record["记录编号"], record["正本相对路径"], record["内容校验值"],
                record["数据结构版本"], record["主要归属类型"], record["主要归属编号"],
                record["主要内容类型"], record["保存层级"], record["数据等级"],
                record["适用范围类型"], record["范围对象编号"], record["信息性质"],
                record["核验结论"], record["信息有效状态"], record["记录管理状态"],
                record["创建日期"], record["更新日期"],
            ))

            for relation in record["关联关系"]:
                if not isinstance(relation, dict):
                    continue
                cursor.execute("""
                    INSERT OR IGNORE INTO 关系索引 VALUES (?, ?, ?, ?)
                """, (
                    record["记录编号"],
                    check.as_text(relation.get("关系类型")),
                    check.as_text(relation.get("目标对象类型")),
                    check.as_text(relation.get("目标对象编号")),
                ))
                relation_count += 1

            if record["数据等级"] == "L3":
                l3_skipped += 1
                continue
            cursor.execute("""
                INSERT INTO 记忆全文 (记录编号, 标题词项, 别名词项, 正文词项)
                VALUES (?, ?, ?, ?)
            """, (
                record["记录编号"],
                tokenize(record["标题"]),
                tokenize(record["别名"]),
                tokenize(record["正文"]),
            ))
            fts_count += 1

        connection.commit()
        connection.close()
        os.replace(tmp_path, db_path)
    except Exception as error:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        print("建索引失败：%s" % repr(error))
        return 1

    print("索引已建立：%s" % db_path)
    print("记录 %d 条；关系 %d 条；FTS5 记录 %d 条；L3 跳过 %d 条；旧格式跳过 %d 条。" % (
        len(records), relation_count, fts_count, l3_skipped, len(skipped_legacy)))
    for path in skipped_legacy:
        print("  W 旧格式记录未入索引：%s" % path)
    return 0


def stats(db_path):
    if not os.path.isfile(db_path):
        print("索引不存在：%s" % db_path)
        return 1
    connection = sqlite3.connect(db_path)
    cursor = connection.cursor()
    version = cursor.execute("PRAGMA user_version").fetchone()[0]
    memory_count = cursor.execute("SELECT COUNT(*) FROM 记忆索引").fetchone()[0]
    relation_count = cursor.execute("SELECT COUNT(*) FROM 关系索引").fetchone()[0]
    fts_count = cursor.execute("SELECT COUNT(*) FROM 记忆全文").fetchone()[0]
    print("数据库：%s" % db_path)
    print("结构版本：%s；记录 %d 条；关系 %d 条；FTS5 记录 %d 条。" % (
        version, memory_count, relation_count, fts_count))
    connection.close()
    return 0


def search(db_path, query):
    if not os.path.isfile(db_path):
        print("索引不存在：%s" % db_path)
        return 1
    tokens = [token for token in jieba.cut(query) if token.strip()]
    if not tokens:
        print("查询为空。")
        return 1
    match = " OR ".join('"%s"' % token.replace('"', '""') for token in tokens)
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    cursor = connection.cursor()
    rows = cursor.execute("""
        SELECT m.记录编号, m.正本相对路径, m.主要内容类型, m.数据等级,
               m.核验结论, m.信息有效状态, m.记录管理状态,
               bm25(记忆全文) AS 分数
        FROM 记忆全文
        JOIN 记忆索引 m ON m.记录编号 = 记忆全文.记录编号
        WHERE 记忆全文 MATCH ?
          AND m.记录管理状态 = '正常'
          AND m.数据等级 <> 'L3'
        ORDER BY 分数
        LIMIT 5
    """, (match,)).fetchall()
    connection.close()

    if not rows:
        print("未找到匹配记录。")
        return 0
    print("查询：%s；命中 %d 条（最多显示 5 条）" % (query, len(rows)))
    for row in rows:
        path = os.path.join(check.ROOT, row["正本相对路径"])
        if not os.path.isfile(path):
            print("  E 正本缺失：%s" % row["正本相对路径"])
            continue
        data, _, err = check.parse_front(path)
        current_hash = sha256_file(path)
        stored_hash = None
        connection = sqlite3.connect(db_path)
        stored_hash = connection.execute(
            "SELECT 内容校验值 FROM 记忆索引 WHERE 记录编号 = ?",
            (row["记录编号"],)).fetchone()[0]
        connection.close()
        status = "哈希一致" if current_hash == stored_hash else "哈希不一致，需重建索引"
        print("  - %s | %s | %s | %s | %s" % (
            row["记录编号"], row["主要内容类型"], row["正本相对路径"],
            "%.4f" % row["分数"], status))
    return 0


def main():
    parser = argparse.ArgumentParser(description="个人助手记忆索引维护")
    parser.add_argument("command", nargs="?", default="build",
                        choices=("build", "stats", "search"))
    parser.add_argument("query", nargs="?", default="")
    parser.add_argument("--db", default=DEFAULT_DB)
    args = parser.parse_args()

    if args.command == "build":
        return build(args.db)
    if args.command == "stats":
        return stats(args.db)
    if args.command == "search":
        if not args.query:
            print("请提供查询词，例如：记忆索引.py search 选型")
            return 2
        return search(args.db, args.query)
    return 2


if __name__ == "__main__":
    sys.exit(main())
