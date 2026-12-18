from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker
import os
from app.utils.runtime_config import bootstrap_runtime_env
from app.utils.runtime_paths import ensure_runtime_db_path

bootstrap_runtime_env()

SQLALCHEMY_DATABASE_URL = os.getenv("DATABASE_URL", f"sqlite:///{ensure_runtime_db_path()}")

_URL = make_url(SQLALCHEMY_DATABASE_URL)
_IS_SQLITE = _URL.get_backend_name() == "sqlite"
# sqlite:// 与 sqlite:///:memory: 都是内存库；两者都不能传 pool_size/max_overflow。
_IS_MEMORY_DB = (_URL.database in (None, "", ":memory:")) or (":memory:" in SQLALCHEMY_DATABASE_URL)

def _env_int(name: str, default: int, minimum: int = 0) -> int:
    """坏配置不能让后端在 import 期崩掉。"""
    try:
        return max(minimum, int(os.getenv(name, str(default))))
    except (TypeError, ValueError):
        return default


# 审核任务并发时会同时占用多个连接。默认 pool_size=5 / max_overflow=10 /
# pool_timeout=30 太小，队列打满后会抛
# "QueuePool limit of size 5 overflow 10 reached, connection timed out"，
# 并让所有接口一起排队挂住。这里改为可配置，默认放大到 20 / 40 / 60s。
_CONNECT_ARGS = {"check_same_thread": False} if _IS_SQLITE else {}
if _IS_SQLITE:
    # 文件库写入天然串行，给足等待时间，避免直接抛 database is locked
    _CONNECT_ARGS["timeout"] = _env_int("SQLITE_BUSY_TIMEOUT", 30, 1)

_POOL_KWARGS = {} if _IS_MEMORY_DB else {
    "pool_size": _env_int("DB_POOL_SIZE", 20, 1),
    "max_overflow": _env_int("DB_MAX_OVERFLOW", 40, 0),
    "pool_timeout": _env_int("DB_POOL_TIMEOUT", 60, 1),
    "pool_recycle": _env_int("DB_POOL_RECYCLE", 1800, 0),
    "pool_pre_ping": True,
}

engine = create_engine(
    SQLALCHEMY_DATABASE_URL, connect_args=_CONNECT_ARGS, **_POOL_KWARGS
)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()


class ReviewForeignKeyError(RuntimeError):
    """Raised when review-module foreign keys cannot be applied."""


class OrphanReviewDataError(ReviewForeignKeyError):
    """Raised when orphan review rows would require silent rewrite."""

    def __init__(self, message, report=None):
        super().__init__(message)
        self.report = report or {}


_DELETED_DOCUMENT_FILENAME = "__deleted_document__"


@event.listens_for(engine, "connect")
def _enable_sqlite_foreign_keys(dbapi_connection, _connection_record):
    if SQLALCHEMY_DATABASE_URL.startswith("sqlite"):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        # WAL 允许读操作与写操作并行，长审核任务落库时不再阻塞列表接口；
        # busy_timeout 让写锁等待而不是立刻报 database is locked。
        try:
            if not _IS_MEMORY_DB:
                cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute(f"PRAGMA busy_timeout={_env_int('SQLITE_BUSY_TIMEOUT', 30, 1) * 1000}")
        except Exception:
            pass
        cursor.close()


def _ensure_legacy_sqlite_columns():
    """为旧版 SQLite 数据库补齐当前代码依赖的列。"""
    inspector = inspect(engine)

    try:
        document_columns = {col['name'] for col in inspector.get_columns('documents')}
    except Exception:
        document_columns = set()

    if document_columns and 'file_size' not in document_columns:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE documents ADD COLUMN file_size BIGINT DEFAULT 0"))
    if document_columns and 'deleted_at' not in document_columns:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE documents ADD COLUMN deleted_at DATETIME"))

    try:
        rule_columns = {col['name'] for col in inspector.get_columns('rules')}
    except Exception:
        rule_columns = set()

    if rule_columns and 'language' not in rule_columns:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE rules ADD COLUMN language VARCHAR DEFAULT 'both'"))
    if rule_columns and 'severity' not in rule_columns:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE rules ADD COLUMN severity VARCHAR DEFAULT 'general'"))

    try:
        review_columns = {col['name'] for col in inspector.get_columns('reviews')}
    except Exception:
        review_columns = set()

    if review_columns and 'completed_at' not in review_columns:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE reviews ADD COLUMN completed_at DATETIME"))
    if review_columns and 'provider' not in review_columns:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE reviews ADD COLUMN provider VARCHAR"))
    review_extra = {
        'stage': "ALTER TABLE reviews ADD COLUMN stage VARCHAR DEFAULT ''",
        'progress': "ALTER TABLE reviews ADD COLUMN progress INTEGER DEFAULT 0",
        'message': "ALTER TABLE reviews ADD COLUMN message TEXT DEFAULT ''",
        'heartbeat_at': "ALTER TABLE reviews ADD COLUMN heartbeat_at DATETIME",
        'error_message': "ALTER TABLE reviews ADD COLUMN error_message TEXT",
        'retry_count': "ALTER TABLE reviews ADD COLUMN retry_count INTEGER DEFAULT 0",
        'worker_id': "ALTER TABLE reviews ADD COLUMN worker_id VARCHAR",
        'started_at': "ALTER TABLE reviews ADD COLUMN started_at DATETIME",
        'filter_mode': "ALTER TABLE reviews ADD COLUMN filter_mode VARCHAR DEFAULT 'pipeline'",
        'visual_document_id': "ALTER TABLE reviews ADD COLUMN visual_document_id INTEGER",
        'pairing_confirmed': "ALTER TABLE reviews ADD COLUMN pairing_confirmed BOOLEAN DEFAULT 0",
        'providers_json': "ALTER TABLE reviews ADD COLUMN providers_json TEXT",
        'requested_by': "ALTER TABLE reviews ADD COLUMN requested_by INTEGER",
    }
    for column_name, stmt in review_extra.items():
        if review_columns and column_name not in review_columns:
            with engine.begin() as conn:
                conn.execute(text(stmt))

    try:
        issue_columns = {col['name'] for col in inspector.get_columns('issues')}
    except Exception:
        issue_columns = set()

    if issue_columns and 'providers' not in issue_columns:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE issues ADD COLUMN providers TEXT"))

    issue_extra = {
        'publish_state': "ALTER TABLE issues ADD COLUMN publish_state VARCHAR DEFAULT 'confirmed'",
        'hold_reason': "ALTER TABLE issues ADD COLUMN hold_reason VARCHAR",
        'issue_kind': "ALTER TABLE issues ADD COLUMN issue_kind VARCHAR",
        'confidence_score': "ALTER TABLE issues ADD COLUMN confidence_score INTEGER",
        'confidence_level': "ALTER TABLE issues ADD COLUMN confidence_level VARCHAR",
        'parse_diagnostic': "ALTER TABLE issues ADD COLUMN parse_diagnostic TEXT",
        'fp_fingerprint': "ALTER TABLE issues ADD COLUMN fp_fingerprint VARCHAR",
        'page_number': "ALTER TABLE issues ADD COLUMN page_number INTEGER",
        'anchor_text': "ALTER TABLE issues ADD COLUMN anchor_text TEXT",
        'anchor_bbox': "ALTER TABLE issues ADD COLUMN anchor_bbox TEXT",
        'section_path': "ALTER TABLE issues ADD COLUMN section_path VARCHAR",
        'evidence_type': "ALTER TABLE issues ADD COLUMN evidence_type VARCHAR",
    }
    for column_name, stmt in issue_extra.items():
        if issue_columns and column_name not in issue_columns:
            with engine.begin() as conn:
                conn.execute(text(stmt))

    try:
        fp_columns = {col['name'] for col in inspector.get_columns('false_positive_memory')}
    except Exception:
        fp_columns = set()
    if fp_columns and 'fingerprint' not in fp_columns:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE false_positive_memory ADD COLUMN fingerprint VARCHAR(512)"))

    try:
        compare_columns = {col['name'] for col in inspector.get_columns('compare_tasks')}
    except Exception:
        compare_columns = set()

    if compare_columns and 'group_id' not in compare_columns:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE compare_tasks ADD COLUMN group_id INTEGER"))
    if compare_columns and 'file_names' not in compare_columns:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE compare_tasks ADD COLUMN file_names TEXT"))
    if compare_columns and 'task_type' not in compare_columns:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE compare_tasks ADD COLUMN task_type VARCHAR DEFAULT 'doc'"))

    try:
        competitor_columns = {col['name'] for col in inspector.get_columns('competitor_tasks')}
    except Exception:
        competitor_columns = set()

    if competitor_columns and 'source_type' not in competitor_columns:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE competitor_tasks ADD COLUMN source_type VARCHAR DEFAULT 'file'"))
    if competitor_columns and 'overall_score' not in competitor_columns:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE competitor_tasks ADD COLUMN overall_score FLOAT DEFAULT 0.0"))
    if competitor_columns and 'experience' not in competitor_columns:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE competitor_tasks ADD COLUMN experience TEXT"))

    try:
        translation_doc_columns = {col['name'] for col in inspector.get_columns('translation_docs')}
    except Exception:
        translation_doc_columns = set()

    if translation_doc_columns and 'source_char_count' not in translation_doc_columns:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE translation_docs ADD COLUMN source_char_count INTEGER DEFAULT 0"))
            conn.execute(text("ALTER TABLE translation_docs ADD COLUMN ai_char_count INTEGER DEFAULT 0"))
            conn.execute(text("ALTER TABLE translation_docs ADD COLUMN memory_char_count INTEGER DEFAULT 0"))

    if translation_doc_columns and 'batch_id' not in translation_doc_columns:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE translation_docs ADD COLUMN batch_id VARCHAR DEFAULT ''"))

    # 知识文件正文快照：runtime 知识目录文件级 ACL 可能拒绝读取，
    # 正文入库后审核模块不依赖物理文件即可取到依据。
    try:
        knowledge_file_columns = {col['name'] for col in inspector.get_columns('knowledge_files')}
    except Exception:
        knowledge_file_columns = set()

    if knowledge_file_columns and 'content' not in knowledge_file_columns:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE knowledge_files ADD COLUMN content TEXT"))

    if translation_doc_columns and 'source_word_count' not in translation_doc_columns:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE translation_docs ADD COLUMN source_word_count INTEGER DEFAULT 0"))
            conn.execute(text("ALTER TABLE translation_docs ADD COLUMN ai_word_count INTEGER DEFAULT 0"))
            conn.execute(text("ALTER TABLE translation_docs ADD COLUMN memory_word_count INTEGER DEFAULT 0"))

    if translation_doc_columns and 'user_id' not in translation_doc_columns:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE translation_docs ADD COLUMN user_id INTEGER"))

    if translation_doc_columns and 'file_size' not in translation_doc_columns:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE translation_docs ADD COLUMN file_size INTEGER DEFAULT 0"))
    if translation_doc_columns and 'duration_ms' not in translation_doc_columns:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE translation_docs ADD COLUMN duration_ms INTEGER DEFAULT 0"))
    if translation_doc_columns and 'bilingual_filename' not in translation_doc_columns:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE translation_docs ADD COLUMN bilingual_filename VARCHAR DEFAULT ''"))

    if translation_doc_columns and 'bilingual_pairs' not in translation_doc_columns:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE translation_docs ADD COLUMN bilingual_pairs TEXT DEFAULT ''"))
    if translation_doc_columns and 'memory_matches' not in translation_doc_columns:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE translation_docs ADD COLUMN memory_matches TEXT DEFAULT ''"))
    if translation_doc_columns and 'self_check_status' not in translation_doc_columns:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE translation_docs ADD COLUMN self_check_status VARCHAR DEFAULT ''"))
    if translation_doc_columns and 'self_check_summary' not in translation_doc_columns:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE translation_docs ADD COLUMN self_check_summary TEXT DEFAULT ''"))
    if translation_doc_columns and 'self_check_issues' not in translation_doc_columns:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE translation_docs ADD COLUMN self_check_issues TEXT DEFAULT ''"))
    if translation_doc_columns and 'self_check_auto_fix' not in translation_doc_columns:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE translation_docs ADD COLUMN self_check_auto_fix TEXT DEFAULT ''"))
    if translation_doc_columns and 'self_checked_at' not in translation_doc_columns:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE translation_docs ADD COLUMN self_checked_at DATETIME"))
    try:
        convert_task_columns = {col['name'] for col in inspector.get_columns('convert_tasks')}
    except Exception:
        convert_task_columns = set()

    if convert_task_columns and 'user_id' not in convert_task_columns:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE convert_tasks ADD COLUMN user_id INTEGER"))
    if convert_task_columns:
        convert_stmts = []
        if 'source_path' not in convert_task_columns:
            convert_stmts.append("ALTER TABLE convert_tasks ADD COLUMN source_path VARCHAR")
        if 'template_path' not in convert_task_columns:
            convert_stmts.append("ALTER TABLE convert_tasks ADD COLUMN template_path VARCHAR")
        if 'output_language' not in convert_task_columns:
            convert_stmts.append("ALTER TABLE convert_tasks ADD COLUMN output_language VARCHAR")
        if convert_stmts:
            with engine.begin() as conn:
                for stmt in convert_stmts:
                    conn.execute(text(stmt))

    try:
        plr_columns = {col['name'] for col in inspector.get_columns('polish_learning_rules')}
    except Exception:
        plr_columns = set()

    if plr_columns:
        stmts = []
        if 'rule_name' not in plr_columns:
            stmts.append("ALTER TABLE polish_learning_rules ADD COLUMN rule_name VARCHAR(128)")
        if 'engine_key' not in plr_columns:
            stmts.append("ALTER TABLE polish_learning_rules ADD COLUMN engine_key VARCHAR(64)")
        if 'description' not in plr_columns:
            stmts.append("ALTER TABLE polish_learning_rules ADD COLUMN description TEXT")
        if stmts:
            with engine.begin() as conn:
                for s in stmts:
                    conn.execute(text(s))

    try:
        qa_msg_columns = {col['name'] for col in inspector.get_columns('qa_messages')}
    except Exception:
        qa_msg_columns = set()

    if qa_msg_columns:
        stmts = []
        if 'search_hit' not in qa_msg_columns:
            stmts.append("ALTER TABLE qa_messages ADD COLUMN search_hit INTEGER DEFAULT 0")
        if 'relevance_score' not in qa_msg_columns:
            stmts.append("ALTER TABLE qa_messages ADD COLUMN relevance_score FLOAT DEFAULT 0.0")
        if 'duration_ms' not in qa_msg_columns:
            stmts.append("ALTER TABLE qa_messages ADD COLUMN duration_ms INTEGER DEFAULT 0")
        if stmts:
            with engine.begin() as conn:
                for s in stmts:
                    conn.execute(text(s))

    try:
        polish_feedback_columns = {col['name'] for col in inspector.get_columns('polish_feedback')}
    except Exception:
        polish_feedback_columns = set()

    if polish_feedback_columns:
        stmts = []
        if 'correction_items' not in polish_feedback_columns:
            stmts.append("ALTER TABLE polish_feedback ADD COLUMN correction_items TEXT")
        if 'polish_session_id' not in polish_feedback_columns:
            stmts.append("ALTER TABLE polish_feedback ADD COLUMN polish_session_id VARCHAR(64)")
        if stmts:
            with engine.begin() as conn:
                for s in stmts:
                    conn.execute(text(s))
                conn.execute(text("CREATE INDEX IF NOT EXISTS ix_polish_feedback_polish_session_id ON polish_feedback (polish_session_id)"))

    try:
        diagnose_tables = set(inspector.get_table_names())
    except Exception:
        diagnose_tables = set()
    if "cat_diagnose_record_lab" in diagnose_tables:
        try:
            diagnose_columns = {col["name"] for col in inspector.get_columns("cat_diagnose_record_lab")}
        except Exception:
            diagnose_columns = set()
        with engine.begin() as conn:
            if "source_name" not in diagnose_columns:
                conn.execute(text("ALTER TABLE cat_diagnose_record_lab ADD COLUMN source_name VARCHAR(255)"))
            conn.execute(text(
                "UPDATE cat_diagnose_record_lab SET ruleable = 1 "
                "WHERE COALESCE(ruleable, 0) = 0 "
                "AND revised IS NOT NULL AND TRIM(revised) != ''"
            ))

def _sqlite_has_fk(inspector, table_name, column_name, referred_table):
    try:
        fks = inspector.get_foreign_keys(table_name)
    except Exception:
        return False
    for fk in fks:
        if fk.get("referred_table") == referred_table and list(fk.get("constrained_columns") or []) == [column_name]:
            return True
    return False


def _table_columns(conn, table_name):
    return [row[1] for row in conn.execute(text(f"PRAGMA table_info({table_name})")).fetchall()]


def _ensure_deleted_document_placeholder(conn):
    row = conn.execute(
        text("SELECT id FROM documents WHERE filename = :name LIMIT 1"),
        {"name": _DELETED_DOCUMENT_FILENAME},
    ).fetchone()
    if row:
        return row[0]
    columns = set(_table_columns(conn, "documents"))
    fields = ["filename"]
    values = [":name"]
    params = {"name": _DELETED_DOCUMENT_FILENAME}
    if "file_type" in columns:
        fields.append("file_type")
        values.append("'unknown'")
    if "file_size" in columns:
        fields.append("file_size")
        values.append("0")
    if "content" in columns:
        fields.append("content")
        values.append("''")
    if "status" in columns:
        fields.append("status")
        values.append("'deleted'")
    if "deleted_at" in columns:
        fields.append("deleted_at")
        values.append("CURRENT_TIMESTAMP")
    conn.execute(
        text(f"INSERT INTO documents ({', '.join(fields)}) VALUES ({', '.join(values)})"),
        params,
    )
    row = conn.execute(
        text("SELECT id FROM documents WHERE filename = :name LIMIT 1"),
        {"name": _DELETED_DOCUMENT_FILENAME},
    ).fetchone()
    return row[0]


def collect_orphan_review_report(conn) -> dict:
    tables = {row[0] for row in conn.execute(text("SELECT name FROM sqlite_master WHERE type='table'")).fetchall()}
    orphan_reviews = []
    orphan_issues = []
    orphan_traces = []
    if "reviews" in tables:
        rows = conn.execute(
            text(
                "SELECT id, document_id FROM reviews "
                "WHERE document_id IS NULL OR document_id NOT IN (SELECT id FROM documents)"
            )
        ).fetchall()
        orphan_reviews = [{"id": row[0], "document_id": row[1], "suggestion": "abort_migration"} for row in rows]
    if "issues" in tables:
        rows = conn.execute(
            text(
                "SELECT id, review_id FROM issues "
                "WHERE review_id IS NULL OR review_id NOT IN (SELECT id FROM reviews)"
            )
        ).fetchall()
        orphan_issues = [{"id": row[0], "review_id": row[1], "suggestion": "abort_migration"} for row in rows]
    if "audit_traces" in tables:
        rows = conn.execute(
            text(
                "SELECT id, review_id FROM audit_traces "
                "WHERE review_id IS NULL OR review_id NOT IN (SELECT id FROM reviews)"
            )
        ).fetchall()
        orphan_traces = [{"id": row[0], "review_id": row[1], "suggestion": "abort_migration"} for row in rows]
    counts = {
        "orphan_reviews": len(orphan_reviews),
        "orphan_issues": len(orphan_issues),
        "orphan_traces": len(orphan_traces),
    }
    return {
        "has_orphans": any(counts.values()),
        "counts": counts,
        "orphan_reviews": orphan_reviews,
        "orphan_issues": orphan_issues,
        "orphan_traces": orphan_traces,
        "summary": counts,
        "recommendation": "abort_migration" if any(counts.values()) else "continue",
    }


def _prepare_review_fk_parents(conn):
    report = collect_orphan_review_report(conn)
    if report.get("has_orphans"):
        raise OrphanReviewDataError(
            "orphan review data blocks FK migration: " + str(report.get("summary") or report),
            report=report,
        )


def _rebuild_sqlite_table_with_fk(conn, table):
    from sqlalchemy.schema import CreateTable

    tmp_name = f"{table.name}__fk_mig"
    conn.execute(text(f"ALTER TABLE {table.name} RENAME TO {tmp_name}"))
    for idx in conn.execute(text(f"PRAGMA index_list({tmp_name})")).fetchall():
        name = idx[1]
        if name and not str(name).startswith("sqlite_autoindex"):
            conn.execute(text(f'DROP INDEX IF EXISTS "{name}"'))
    conn.execute(CreateTable(table))
    old_cols = set(_table_columns(conn, tmp_name))
    shared = [column.name for column in table.columns if column.name in old_cols]
    col_sql = ", ".join(shared)
    conn.execute(text(f"INSERT INTO {table.name} ({col_sql}) SELECT {col_sql} FROM {tmp_name}"))
    conn.execute(text(f"DROP TABLE {tmp_name}"))


def _ensure_review_foreign_keys():
    if not SQLALCHEMY_DATABASE_URL.startswith("sqlite"):
        return
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    needed = []
    if "reviews" in tables and not _sqlite_has_fk(inspector, "reviews", "document_id", "documents"):
        needed.append("reviews")
    if "issues" in tables and not _sqlite_has_fk(inspector, "issues", "review_id", "reviews"):
        needed.append("issues")
    if "audit_traces" in tables and not _sqlite_has_fk(inspector, "audit_traces", "review_id", "reviews"):
        needed.append("audit_traces")
    if not needed:
        return
    from app.models.audit_trace import AuditTrace
    from app.models.issue import Issue
    from app.models.review import Review

    table_map = {
        "issues": Issue.__table__,
        "audit_traces": AuditTrace.__table__,
        "reviews": Review.__table__,
    }
    try:
        with engine.begin() as conn:
            conn.execute(text("PRAGMA foreign_keys=OFF"))
            _prepare_review_fk_parents(conn)
            if "reviews" in needed:
                for child in ("issues", "audit_traces"):
                    if child in tables and child not in needed:
                        needed.append(child)
            for name in ("reviews", "issues", "audit_traces"):
                if name in needed:
                    _rebuild_sqlite_table_with_fk(conn, table_map[name])
            violations = conn.execute(text("PRAGMA foreign_key_check")).fetchall()
            if violations:
                raise ReviewForeignKeyError(f"foreign key check failed: {violations[:5]}")
    except ReviewForeignKeyError:
        raise
    except Exception as exc:
        raise ReviewForeignKeyError(f"failed to apply review foreign keys: {exc}") from exc

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

def _ensure_supplement_schema():
    """review_supplement_feedback 表结构迁移。

    PR #159 已建的老表：review_id/issue_id NOT NULL，无批量导入字段。
    新结构：review_id/issue_id 可空（批量导入不绑定审核任务），新增
    doc_name/page/annotation_type/author/comment/layer/expected_rule/source/batch_name。
    对已存在的老表重建（保留数据），对不存在的表由 create_all 直接建新结构。
    """
    if not SQLALCHEMY_DATABASE_URL.startswith("sqlite"):
        return
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    if "review_supplement_feedback" not in tables:
        return
    cols = {col["name"] for col in inspector.get_columns("review_supplement_feedback")}
    new_cols = {"doc_name", "page", "annotation_type", "author", "comment",
                "layer", "expected_rule", "source", "batch_name"}
    needs_rebuild = bool(new_cols - cols)
    if not needs_rebuild:
        for col in inspector.get_columns("review_supplement_feedback"):
            if col["name"] in {"review_id", "issue_id"} and not col.get("nullable", True):
                needs_rebuild = True
                break
    if not needs_rebuild:
        return
    from app.models.supplement_feedback import SupplementFeedback
    with engine.begin() as conn:
        conn.execute(text("PRAGMA foreign_keys=OFF"))
        _rebuild_sqlite_table_with_fk(conn, SupplementFeedback.__table__)
        conn.execute(text("PRAGMA foreign_keys=ON"))

def create_tables():
    from app.models import user, document, review, issue, rule, audit_basis, term, compare_task, compare_diff, compare_config, memory, translation_doc, knowledge, polished_document, polished_document_lab, convert_task, convert_rule, polish_feedback, polish_feedback_lab, qa_feedback, qa_history, audit_trace, competitor_task, cat_analysis_session, cat_analysis_session_lab, cat_decision_record, cat_decision_record_lab, false_positive_memory, supplement_feedback, qa_card
    from app.models import cat_diagnose_record_lab
    from app.models import user, document, review, issue, rule, audit_basis, term, compare_task, compare_diff, compare_config, memory, translation_doc, knowledge, polished_document, convert_task, convert_rule, polish_feedback, qa_feedback, qa_history, audit_trace, competitor_task, competitor_comparison, cat_analysis_session, cat_decision_record, false_positive_memory
    from app.models import review_backtest_run
    from app.models import notification
    Base.metadata.create_all(bind=engine)
    _ensure_legacy_sqlite_columns()
    _ensure_review_foreign_keys()
    _ensure_supplement_schema()
