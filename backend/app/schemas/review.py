from pydantic import BaseModel
from typing import Optional
from datetime import datetime


class ReviewProgress(BaseModel):
    status: str = "unknown"
    step: str = ""
    progress: int = 0
    message: str = ""
    timestamp: str = ""

class ReviewJudgmentStats(BaseModel):
    confirmed: int = 0
    false_positive: int = 0
    pending: int = 0
    manual: int = 0
    visible: int = 0
    hold: int = 0

class ReviewCreate(BaseModel):
    document_id: int
    mode: str = "hybrid"
    provider: Optional[str] = None
    visual_document_id: Optional[int] = None
    pairing_confirmed: bool = False

class SnippetReviewCreate(BaseModel):
    text: str
    mode: str = "hybrid"
    provider: Optional[str] = None
    force: bool = True

class Review(BaseModel):
    id: int
    document_id: int
    document_name: str = ""
    document_file_type: str = ""
    mode: str
    status: str
    total_issues: int
    summary: Optional[str] = ""
    created_at: datetime
    completed_at: Optional[datetime] = None
    progress: Optional[ReviewProgress] = None
    judgment_stats: Optional[ReviewJudgmentStats] = None

    class Config:
        orm_mode = True

class IssueCreate(BaseModel):
    review_id: int
    severity: str
    category: str
    rule: str
    chapter: str
    original_text: str
    context: str = ""
    suggestion: str = ""
    description: str = ""
    audit_basis: str = ""
    confidence: int = 0
    source: str = "rule"
    position: str = "{}"
    status: str = "pending"
    providers: Optional[str] = None  # JSON array string: '["qwen","deepseek"]'
    # HOLD 一等状态：AI/规则疑点不再被硬删，统一进入待裁定池。
    publish_state: str = "confirmed"
    hold_reason: str = ""
    issue_kind: str = ""
    confidence_score: int = 0
    confidence_level: str = ""
    parse_diagnostic: str = ""
    fp_fingerprint: str = ""
    page_number: Optional[int] = None
    anchor_text: str = ""
    anchor_bbox: str = ""
    section_path: str = ""
    evidence_type: str = ""

class Issue(BaseModel):
    id: int
    review_id: int
    severity: str
    category: str
    rule: str
    chapter: str
    original_text: str
    context: str
    suggestion: str
    description: str
    audit_basis: str
    confidence: int
    source: str
    status: str
    position: str
    providers: Optional[str] = None  # JSON array: ["qwen","deepseek"]
    publish_state: str = "confirmed"
    visibility: str = "visible"
    hold_reason: Optional[str] = None
    issue_kind: Optional[str] = None
    confidence_score: Optional[int] = None
    confidence_level: Optional[str] = None
    parse_diagnostic: Optional[str] = None
    fp_fingerprint: Optional[str] = None
    page_number: Optional[int] = None
    anchor_text: Optional[str] = None
    anchor_bbox: Optional[str] = None
    section_path: Optional[str] = None
    evidence_type: Optional[str] = None

    class Config:
        orm_mode = True

class IssueUpdate(BaseModel):
    status: str


class FalsePositiveMemoryItem(BaseModel):
    id: int
    source_issue_id: int
    signature: str
    rule: str = ""
    category: str = ""
    original_text: str = ""
    created_at: Optional[datetime] = None
    review_id: Optional[int] = None
    document_id: Optional[int] = None
    document_name: str = ""


class FalsePositiveMemoryListResponse(BaseModel):
    items: list[FalsePositiveMemoryItem]
    total: int


class PositionObject(BaseModel):
    start: int = 0
    end: int = 0
    area: str = ""
    page: Optional[int] = None


class VisualVerification(BaseModel):
    visual_status: str = "skipped"
    provider: str = ""
    reason: str = ""
    attempts: int = 0
    status: str = "skipped"
    error_code: Optional[str] = None
    verified_at: Optional[str] = None
    evidence_page: Optional[int] = None
    crop_used: Optional[str] = None
    crop_source: Optional[str] = None
    evidence_path: Optional[str] = None
    bbox: Optional[list[float]] = None


class StageDiagnostics(BaseModel):
    stage: str
    input_count: int = 0
    output_count: int = 0
    dropped_count: int = 0
    duration_ms: int = 0
    errors: list[str] = []
    drop_reasons: dict[str, int] = {}


class BasisTrace(BaseModel):
    basis_source: str = "none"
    basis_signature: str = ""
    basis_labels: list[str] = []
    basis_version: str = "review-basis-v1"
    es_available: bool = False
    fallback: bool = False
    fallback_reason: str = ""
    review_id: Optional[int] = None
    issue_id: Optional[int] = None
    candidate_id: Optional[str] = None
    rule_id: str = ""
    basis_query: str = ""
    basis_documents: list[str] = []
    provider: str = ""
    created_at: Optional[str] = None
    status: str = "empty"


class IssueV2(Issue):
    schema_version: str = "v2"
    position_object: Optional[PositionObject] = None
    providers_list: Optional[list[str]] = None
    visual_verification: Optional[VisualVerification] = None
