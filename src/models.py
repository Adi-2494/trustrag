"""
Domain models shared by the pipeline, the API and the UI.

TypedDicts rather than dataclasses: the same objects are cached as JSON, returned by the HTTP API and shown in
the UI, so keeping them as plain dicts avoids conversion code at every boundary, while mypy still checks every
field name and type (see docs/adr/0004-typeddict-domain-models.md).
"""

from typing import Literal, NotRequired

# typing_extensions.TypedDict: FastAPI/pydantic need it to build response schemas on Python < 3.12.
from typing_extensions import TypedDict


class CallUsage(TypedDict):
    """Per-request aggregate of model calls and token usage (P9-AC1, SPEC-GAP-131).

    All token fields are 0 when the provider returns no usage data (e.g. FakeLLM, claude_code
    CLI); they are never fabricated.  cache_hit reflects the S3 answer cache, not prompt caching.
    """

    calls: int  # model calls made while serving this request
    input_tokens: int  # summed input tokens (0 when provider returns no usage)
    output_tokens: int  # summed output tokens (0 when provider returns no usage)
    cache_read_input_tokens: int  # 0 unless prompt-caching hit on the API path
    cache_hit: bool  # True when the S3 answer cache served this result without any model call


Risk = Literal["LOW", "MEDIUM", "HIGH"]
ClaimStatus = Literal["SUPPORTED", "PARTIALLY_SUPPORTED", "NOT_SUPPORTED"]


class Page(TypedDict):
    text: str
    file_name: str
    page: int
    ocr: bool


class Chunk(TypedDict):
    id: str
    text: str
    file_name: str
    page: int


class RetrievedChunk(Chunk):
    distance: float | None  # semantic distance; None when only keyword search found the chunk


class Claim(TypedDict):
    claim: str
    status: ClaimStatus
    quote: str
    file_name: str | None
    page: int | None
    reason: str
    quote_found: bool


class Verification(TypedDict):
    refused: bool
    claims: list[Claim]
    trust_score: float | None


class AIVerdict(TypedDict):
    verdict: Literal["SAFE", "SUSPICIOUS"]
    risk: Risk
    reason: str


class ScanFinding(TypedDict):
    chunk_id: str
    file_name: str
    page: int
    risk: Risk
    rules: list[str]
    reason: str
    text: str


class ScanReport(TypedDict):
    scanned: int
    ai_checked: int
    flagged: list[ScanFinding]
    llm_checked: bool
    excluded_risks: NotRequired[list[str]]


class UploadResult(TypedDict):
    file_name: str
    pages: int
    chunks_indexed: int
    chunks_removed: int
    report: ScanReport
    usage: NotRequired[CallUsage]  # P9-AC1: per-request call/token totals; absent in pre-P9 callers (B7 compat)


class AskResult(TypedDict):
    question: str
    answer: str
    refused: bool
    chunks: list[RetrievedChunk]
    verification: Verification | None
    seconds: float
    request_id: str
    usage: NotRequired[CallUsage]  # P9-AC1: per-request call/token totals; absent in pre-P9 callers (B7 compat)


class Principal(TypedDict):
    account_id: str  # 32 lowercase hex chars, random; never the username
    username: str  # canonical form


class SessionInfo(TypedDict):
    token: str  # returned once at login; only sha256(token) is stored
    username: str
    expires_at: float  # absolute expiry, epoch seconds


class WorkspaceInfo(TypedDict):
    workspace: str  # "acct-<32 hex>" for account workspaces (opaque to clients)
    created_at: float


class WorkspaceList(TypedDict):
    workspaces: list[WorkspaceInfo]
