"""SQLite 数据库：保存按登录账号隔离的业务记录（ASR 转写、OCR 识别、个人偏好、工位待办、终端命令组）与聊天大厅工位认领、留言板。

- 数据库文件位于根目录 data/hannishub.db（不入库），可用环境变量 HANNISHUB_DB_PATH 覆盖（测试用临时库）。
- 每条记录带 owner 列（登录用户名），查询时按 owner 过滤，因此 data/ 下的文件不再需要按用户分目录。
- 只使用 Python 标准库 sqlite3；WAL 模式允许后台任务写入时页面并发读取。
- 表结构通过 PRAGMA user_version 递增迁移，_MIGRATIONS 只追加不修改。
"""

from __future__ import annotations

import fcntl
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

# 模块位于子目录，ROOT_DIR 指向项目根目录
ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = ROOT_DIR / "data" / "hannishub.db"

# 第 N 项把库从版本 N 升级到 N+1
_MIGRATIONS: list[str] = [
    """
    CREATE TABLE asr_records (
        id                TEXT PRIMARY KEY,
        owner             TEXT NOT NULL,
        name              TEXT NOT NULL,
        original_filename TEXT NOT NULL DEFAULT '',
        uploaded_at       REAL NOT NULL,
        duration          REAL,
        chunks            INTEGER,
        text_length       INTEGER NOT NULL DEFAULT 0,
        status            TEXT NOT NULL,
        progress          REAL NOT NULL DEFAULT 0,
        progress_detail   TEXT NOT NULL DEFAULT '',
        error             TEXT,
        transcript        TEXT,
        extraction        TEXT
    );
    CREATE INDEX asr_records_owner ON asr_records(owner, uploaded_at DESC);

    CREATE TABLE ocr_records (
        id              TEXT PRIMARY KEY,
        owner           TEXT NOT NULL,
        name            TEXT NOT NULL,
        filename        TEXT NOT NULL,
        extension       TEXT NOT NULL,
        kind            TEXT NOT NULL,
        size            INTEGER NOT NULL DEFAULT 0,
        task            TEXT NOT NULL,
        fields          TEXT NOT NULL DEFAULT '',
        question        TEXT NOT NULL DEFAULT '',
        pipeline        TEXT NOT NULL DEFAULT 'ocr',
        status          TEXT NOT NULL,
        progress        REAL NOT NULL DEFAULT 0,
        progress_detail TEXT NOT NULL DEFAULT '',
        error           TEXT,
        warning         TEXT,
        chars           INTEGER NOT NULL DEFAULT 0,
        latency_ms      INTEGER,
        pages           INTEGER,
        created_at      TEXT NOT NULL,
        updated_at      TEXT NOT NULL,
        result          TEXT,
        parsed          TEXT
    );
    CREATE INDEX ocr_records_owner ON ocr_records(owner, created_at DESC);

    CREATE TABLE user_settings (
        owner      TEXT NOT NULL,
        key        TEXT NOT NULL,
        value      TEXT NOT NULL,
        updated_at REAL NOT NULL,
        PRIMARY KEY (owner, key)
    );
    """,
    # v2：工位待办（按账号隔离）与聊天大厅工位认领（每个工位最多一人、每人最多一个工位）
    """
    CREATE TABLE todos (
        id         TEXT PRIMARY KEY,
        owner      TEXT NOT NULL,
        title      TEXT NOT NULL,
        note       TEXT NOT NULL DEFAULT '',
        list       TEXT NOT NULL DEFAULT '',
        priority   INTEGER NOT NULL DEFAULT 0,
        due_date   TEXT NOT NULL DEFAULT '',
        my_day     TEXT NOT NULL DEFAULT '',
        done       INTEGER NOT NULL DEFAULT 0,
        done_at    REAL,
        subtasks   TEXT NOT NULL DEFAULT '[]',
        sort       REAL NOT NULL DEFAULT 0,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL
    );
    CREATE INDEX todos_owner ON todos(owner, done, sort);

    CREATE TABLE lobby_desks (
        desk       TEXT PRIMARY KEY,
        owner      TEXT NOT NULL UNIQUE,
        claimed_at REAL NOT NULL
    );
    """,
    # v3：聊天大厅留言板（所有人共享的便签墙，owner 为作者，用于撕掉自己的便签与删除账号时清理）
    """
    CREATE TABLE lobby_notes (
        id         TEXT PRIMARY KEY,
        owner      TEXT NOT NULL,
        name       TEXT NOT NULL,
        text       TEXT NOT NULL,
        color      TEXT NOT NULL,
        created_at REAL NOT NULL
    );
    CREATE INDEX lobby_notes_created ON lobby_notes(created_at DESC);
    CREATE INDEX lobby_notes_owner ON lobby_notes(owner, created_at DESC);
    """,
    # v4：终端顶部命令组（按账号隔离）；commands 为 JSON 字符串，执行时逐条写入新 PTY
    """
    CREATE TABLE terminal_command_groups (
        id         TEXT PRIMARY KEY,
        owner      TEXT NOT NULL,
        name       TEXT NOT NULL,
        commands   TEXT NOT NULL,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL
    );
    CREATE INDEX terminal_command_groups_owner ON terminal_command_groups(owner, created_at);
    """,
    # v5：私聊联系人与按账号隔离的消息副本
    """
    CREATE TABLE lobby_contacts (owner TEXT PRIMARY KEY, id TEXT NOT NULL UNIQUE);
    CREATE TABLE lobby_messages (
        seq INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT NOT NULL, peer TEXT NOT NULL,
        request_id TEXT NOT NULL, outgoing INTEGER NOT NULL, text TEXT NOT NULL,
        created_at REAL NOT NULL, UNIQUE(owner, peer, request_id, outgoing)
    );
    CREATE INDEX lobby_messages_owner ON lobby_messages(owner, peer, seq);
    CREATE TABLE lobby_reads (owner TEXT NOT NULL, peer TEXT NOT NULL, seq INTEGER NOT NULL,
        PRIMARY KEY(owner, peer));
    """,
    # v6：功能改进建议板（聊天室右侧，所有账号共享；owner 为提出人，status 由管理员维护）
    """
    CREATE TABLE feature_requests (
        id         TEXT PRIMARY KEY,
        owner      TEXT NOT NULL,
        name       TEXT NOT NULL,
        text       TEXT NOT NULL,
        status     TEXT NOT NULL DEFAULT 'open',
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL
    );
    CREATE INDEX feature_requests_created ON feature_requests(created_at DESC);
    CREATE INDEX feature_requests_owner ON feature_requests(owner, created_at DESC);
    """,
    # v7：大厅街机连连看排行榜（每个账号每个模式 / 每天只保留最高分；闯关的 day 为空字符串）
    """
    CREATE TABLE linkup_scores (
        owner      TEXT NOT NULL,
        mode       TEXT NOT NULL,
        day        TEXT NOT NULL,
        name       TEXT NOT NULL,
        score      INTEGER NOT NULL,
        level      INTEGER NOT NULL,
        cleared    INTEGER NOT NULL DEFAULT 0,
        plays      INTEGER NOT NULL DEFAULT 1,
        updated_at REAL NOT NULL,
        PRIMARY KEY (owner, mode, day)
    );
    CREATE INDEX linkup_scores_rank ON linkup_scores(mode, day, score DESC);
    """,
    # v8：每条待办的进度记录，随原待办按账号隔离
    """
    ALTER TABLE todos ADD COLUMN progress TEXT NOT NULL DEFAULT '[]';
    """,
    # v9：待办执行状态（not_started / in_progress / blocked），完成状态仍由 done / done_at 独立管理
    """
    ALTER TABLE todos ADD COLUMN status TEXT NOT NULL DEFAULT 'not_started';
    """,
    # v10：待办分区（如「工作」「学习」），每个分区的待办互相独立；旧待办在首次读取时归入自动创建的默认分区
    """
    CREATE TABLE todo_spaces (
        id         TEXT PRIMARY KEY,
        owner      TEXT NOT NULL,
        name       TEXT NOT NULL,
        sort       REAL NOT NULL DEFAULT 0,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL
    );
    CREATE INDEX todo_spaces_owner ON todo_spaces(owner, sort);
    ALTER TABLE todos ADD COLUMN space TEXT NOT NULL DEFAULT '';
    """,
    # v11：私聊双方副本引用同一份附件
    """
    ALTER TABLE lobby_messages ADD COLUMN attachment_id TEXT;
    CREATE INDEX lobby_messages_attachment ON lobby_messages(attachment_id, owner, peer)
        WHERE attachment_id IS NOT NULL;
    """,
    # v12：转写历史可以关联抖音原视频。
    """
    ALTER TABLE asr_records ADD COLUMN source_url TEXT;
    """,
    # v13：提示词大厅（收集的提示词与自定义 Label 标签，按账号隔离）
    """
    CREATE TABLE prompt_lobby_labels (
        id         TEXT PRIMARY KEY,
        owner      TEXT NOT NULL,
        name       TEXT NOT NULL,
        color      TEXT NOT NULL DEFAULT '',
        sort       REAL NOT NULL DEFAULT 0,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        UNIQUE(owner, name)
    );
    CREATE INDEX prompt_lobby_labels_owner ON prompt_lobby_labels(owner, sort, created_at);

    CREATE TABLE prompt_lobby_items (
        id         TEXT PRIMARY KEY,
        owner      TEXT NOT NULL,
        title      TEXT NOT NULL DEFAULT '',
        content    TEXT NOT NULL,
        note       TEXT NOT NULL DEFAULT '',
        labels     TEXT NOT NULL DEFAULT '[]',
        pinned     INTEGER NOT NULL DEFAULT 0,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL
    );
    CREATE INDEX prompt_lobby_items_owner ON prompt_lobby_items(owner, pinned DESC, updated_at DESC);
    """,
    # v14：工位待办口径归一（priority 仅 1..3，done=1 同步 status='done' 与 done_at）并新增 my_day_set_at
    """
    ALTER TABLE todos ADD COLUMN my_day_set_at REAL;
    UPDATE todos SET priority = 2 WHERE priority IS NULL OR priority NOT IN (1, 2, 3);
    UPDATE todos SET status = 'done' WHERE done = 1 AND status != 'done';
    UPDATE todos SET status = 'not_started' WHERE done = 0 AND status = 'done';
    UPDATE todos SET done_at = COALESCE(updated_at, created_at, strftime('%s', 'now')) WHERE done = 1 AND done_at IS NULL;
    """,
    # v15：Jasna 未完成上传的分片校验值和可下载的任务结果
    """
    CREATE TABLE jasna_uploads (
        owner TEXT NOT NULL,
        id TEXT NOT NULL,
        name TEXT NOT NULL,
        size INTEGER NOT NULL,
        modified INTEGER NOT NULL,
        chunk_size INTEGER NOT NULL,
        chunks TEXT NOT NULL DEFAULT '{}',
        updated REAL NOT NULL,
        PRIMARY KEY(owner, id)
    );
    CREATE TABLE jasna_results (
        owner TEXT NOT NULL,
        id TEXT NOT NULL,
        created REAL NOT NULL,
        summary TEXT NOT NULL,
        path TEXT NOT NULL,
        signature TEXT NOT NULL,
        PRIMARY KEY(owner, id)
    );
    CREATE INDEX jasna_results_history ON jasna_results(owner, created DESC);
    """,
    # v16：HTML 中转发布的单文件页面（内容直接存库，id 即公开链接）
    """
    CREATE TABLE html_relay_pages (
        owner TEXT NOT NULL,
        id TEXT NOT NULL PRIMARY KEY,
        title TEXT NOT NULL,
        content BLOB NOT NULL,
        size INTEGER NOT NULL,
        created REAL NOT NULL,
        updated REAL NOT NULL
    );
    CREATE INDEX html_relay_pages_owner ON html_relay_pages(owner, updated DESC);
    """,
    # v17：下载器使用的限时单文件票据，仅存摘要
    """
    CREATE TABLE jasna_links (
        digest TEXT PRIMARY KEY,
        owner TEXT NOT NULL,
        task_id TEXT,
        path TEXT NOT NULL,
        signature TEXT NOT NULL,
        expires INTEGER NOT NULL
    );
    CREATE INDEX jasna_links_expiry ON jasna_links(expires);
    """,
    # v18：已有下载不断线，旧 Hub 仍按 expires > 当前时间检查票据。
    # 用 SQLite 最大整数表示永久；只转换尚未过期的票据，兼容旧进程后续签发。
    """
    UPDATE jasna_links SET expires = 9223372036854775807 WHERE expires > unixepoch();
    CREATE TRIGGER jasna_links_legacy_insert AFTER INSERT ON jasna_links
    WHEN NEW.expires > unixepoch() AND NEW.expires < 9223372036854775807
    BEGIN
        UPDATE jasna_links SET expires = 9223372036854775807
        WHERE digest = NEW.digest AND owner = NEW.owner;
    END;
    """,
    # v19：按入队顺序调度 Jasna，参数快照不随页面预设变化。
    """
    CREATE TABLE jasna_queue (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        owner TEXT NOT NULL,
        input TEXT NOT NULL,
        profile TEXT NOT NULL,
        config TEXT NOT NULL,
        submitted REAL,
        error TEXT,
        UNIQUE(owner, input)
    );
    """,
    # v20：等待项手动排序。未拖动过的行为空，按编号排列，新入队项始终排在末尾。
    """
    ALTER TABLE jasna_queue ADD COLUMN position INTEGER;
    """,
    # v21：从 GPU 服务器采集的 Claude 对话索引，正文在 data/claude_sessions/。
    """
    CREATE TABLE claude_sessions (
        owner TEXT NOT NULL,
        id TEXT NOT NULL,
        cwd TEXT NOT NULL,
        root TEXT NOT NULL,
        parents TEXT NOT NULL,
        custom_title TEXT NOT NULL,
        ai_title TEXT NOT NULL,
        first_prompt TEXT NOT NULL,
        model TEXT NOT NULL,
        created REAL,
        updated REAL,
        archived INTEGER NOT NULL DEFAULT 0,
        offset INTEGER NOT NULL,
        anchor TEXT NOT NULL,
        size INTEGER NOT NULL,
        revision INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(owner, id)
    );
    """,
    # v22：import 目录已登记过的文件版本，避免失败或移出队列后反复自动入队。
    # 成片改为单独存放在 output 目录，原默认模板的 _out 后缀随之去掉。
    """
    CREATE TABLE jasna_imports (
        owner TEXT NOT NULL,
        path TEXT NOT NULL,
        signature TEXT NOT NULL,
        PRIMARY KEY(owner, path)
    );
    UPDATE user_settings SET value = replace(value, '"{original}_out"', '"{original}"') WHERE key = 'jasna_profiles';
    UPDATE jasna_queue SET config = replace(config, '"{original}_out"', '"{original}"');
    """,
]

_init_lock = threading.Lock()
_initialized_path: Path | None = None


def db_path() -> Path:
    """当前使用的数据库路径；每次读取环境变量，便于测试切换临时库。"""
    override = os.environ.get("HANNISHUB_DB_PATH")
    return Path(override).expanduser() if override else DEFAULT_DB_PATH


def _open(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), timeout=15, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 15000")
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    for index in range(version, len(_MIGRATIONS)):
        # executescript 会自动提交，因此版本号与表结构放在同一脚本中原子生效
        conn.executescript(f"BEGIN;\n{_MIGRATIONS[index]}\nPRAGMA user_version = {index + 1};\nCOMMIT;")


def _ensure_schema(path: Path) -> None:
    global _initialized_path
    if _initialized_path == path:
        return
    with _init_lock:
        if _initialized_path == path:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        # Hub、调度器和修复服务可能同时首次连接，读取版本和执行迁移需跨进程互斥。
        with path.with_name(path.name + ".migrate.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            conn = _open(path)
            try:
                conn.execute("PRAGMA journal_mode = WAL")
                _migrate(conn)
            finally:
                conn.close()
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
        _initialized_path = path


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    """打开一个连接（自动建表），退出时关闭；连接为自动提交模式，多语句写入请用 transaction()。"""
    path = db_path()
    _ensure_schema(path)
    conn = _open(path)
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def transaction() -> Iterator[sqlite3.Connection]:
    """在 IMMEDIATE 事务中执行多条语句，异常时整体回滚。"""
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")


def row_dict(row: sqlite3.Row | None, exclude: tuple[str, ...] = ()) -> dict[str, Any] | None:
    """把一行转换为普通字典，可排除大字段（如全文）。"""
    if row is None:
        return None
    return {key: row[key] for key in row.keys() if key not in exclude}


def get_user_setting(owner: str, key: str) -> str | None:
    """读取某个账号的个人偏好，未设置时返回 None。"""
    with connect() as conn:
        row = conn.execute("SELECT value FROM user_settings WHERE owner = ? AND key = ?", (owner, key)).fetchone()
    return None if row is None else str(row["value"])


def set_user_setting(owner: str, key: str, value: str) -> None:
    """写入某个账号的个人偏好。"""
    with connect() as conn:
        conn.execute(
            "INSERT INTO user_settings(owner, key, value, updated_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(owner, key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            (owner, key, value, time.time()),
        )


def purge_owner_settings(owner: str) -> None:
    """删除账号时清理其个人偏好。"""
    with connect() as conn:
        conn.execute("DELETE FROM user_settings WHERE owner = ?", (owner,))
