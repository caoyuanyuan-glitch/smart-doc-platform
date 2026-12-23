from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, Text
from app.database import Base
from datetime import datetime

class Issue(Base):
    __tablename__ = "issues"
    
    id = Column(Integer, primary_key=True, index=True)
    review_id = Column(Integer, ForeignKey("reviews.id", ondelete="CASCADE"), nullable=False, index=True)
    severity = Column(String)
    category = Column(String)
    rule = Column(String)
    chapter = Column(String)
    original_text = Column(Text)
    context = Column(Text)
    suggestion = Column(Text)
    description = Column(Text)
    audit_basis = Column(Text)
    confidence = Column(Integer)
    source = Column(String)
    status = Column(String, default="pending")
    position = Column(Text)
    providers = Column(Text, nullable=True)  # JSON array: ["qwen","deepseek"] — 多模型交叉验证
    # 发布态：confirmed=可进入问题表；hold=需人工裁定；suppressed=不进入用户视图（本职方案不使用 rejected）
    publish_state = Column(String, default="confirmed", index=True)
    hold_reason = Column(String, nullable=True)
    issue_kind = Column(String, nullable=True)
    confidence_score = Column(Integer, nullable=True)
    confidence_level = Column(String, nullable=True)
    parse_diagnostic = Column(Text, nullable=True)
    fp_fingerprint = Column(String, nullable=True)
    page_number = Column(Integer, nullable=True)
    anchor_text = Column(Text, nullable=True)
    anchor_bbox = Column(Text, nullable=True)
    section_path = Column(String, nullable=True)
    evidence_type = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
