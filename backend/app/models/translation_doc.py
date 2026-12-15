from sqlalchemy import Column, Integer, String, DateTime, Text
from app.database import Base
from datetime import datetime

BILINGUAL_FILE_TYPES = {"docx", "doc", "xlsx", "xls", "xlsm", "xltx", "xltm", "pptx", "ppt"}


class TranslationDoc(Base):
    __tablename__ = "translation_docs"

    id = Column(Integer, primary_key=True, index=True)
    filename = Column(String, nullable=False)
    file_type = Column(String, default="")
    source_lang = Column(String, default="zh")
    target_lang = Column(String, default="en")
    engine = Column(String, default="ai")
    model = Column(String, default="kimi")
    original_content = Column(Text, default="")
    translated_content = Column(Text, default="")
    translated_filename = Column(String, default="")
    bilingual_filename = Column(String, default="")
    original_preview = Column(Text, default="")
    translated_preview = Column(Text, default="")
    bilingual_pairs = Column(Text, default="")
    memory_matches = Column(Text, default="")
    self_check_status = Column(String, default="")
    self_check_summary = Column(Text, default="")
    self_check_issues = Column(Text, default="")
    self_check_auto_fix = Column(Text, default="")
    self_checked_at = Column(DateTime, nullable=True)
    source_char_count = Column(Integer, default=0)
    ai_char_count = Column(Integer, default=0)
    memory_char_count = Column(Integer, default=0)
    source_word_count = Column(Integer, default=0)
    ai_word_count = Column(Integer, default=0)
    memory_word_count = Column(Integer, default=0)
    batch_id = Column(String, default="", index=True)
    user_id = Column(Integer, index=True, nullable=True)
    file_size = Column(Integer, default=0)
    duration_ms = Column(Integer, default=0)
    created_at = Column(DateTime, default=datetime.utcnow)

    @property
    def bilingual_available(self) -> bool:
        file_type = str(self.file_type or "").replace(".", "").strip().lower()
        if not file_type:
            file_type = str(self.filename or "").rsplit(".", 1)[-1].strip().lower()
        if file_type not in BILINGUAL_FILE_TYPES:
            return False
        if str(self.bilingual_pairs or "").strip():
            return True
        return bool(str(self.original_content or "").strip() and str(self.translated_content or "").strip())
