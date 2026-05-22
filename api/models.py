from datetime import datetime
from enum import Enum
from typing import Optional
from pydantic import BaseModel, Field
import uuid


class JobStatus(str, Enum):
    PENDING = "pending"
    UPLOADING = "uploading"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class TranscriptionProvider(str, Enum):
    GEMINI = "gemini"
    WHISPER = "whisper_local"


class UploadRequest(BaseModel):
    filename: str = Field(..., description="Nome do arquivo original")
    content_type: str = Field(..., description="MIME type do arquivo")
    provider: TranscriptionProvider = Field(default=TranscriptionProvider.GEMINI)
    webhook_url: Optional[str] = Field(None, description="URL para callback quando completar")


class UploadResponse(BaseModel):
    job_id: str = Field(..., description="ID único do job")
    upload_url: str = Field(..., description="URL pré-assinada para upload")
    expires_at: datetime = Field(..., description="Quando a URL expira")
    max_size_mb: int = Field(default=1024, description="Tamanho máximo em MB")


class ProcessRequest(BaseModel):
    job_id: str = Field(..., description="ID do job para processar")
    gemini_api_key: Optional[str] = Field(None, description="Chave API do Gemini (se usando Gemini)")
    segment_duration_minutes: int = Field(default=15, description="Duração dos segmentos em minutos")


class JobStatusResponse(BaseModel):
    job_id: str
    status: JobStatus
    filename: str
    provider: TranscriptionProvider
    progress: float = Field(0.0, description="Progresso de 0 a 100")
    created_at: datetime
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    estimated_completion: Optional[datetime] = None
    error_message: Optional[str] = None
    result_url: Optional[str] = Field(None, description="URL para download quando completado")
    file_size_mb: Optional[float] = None
    duration_minutes: Optional[float] = None


class JobListResponse(BaseModel):
    jobs: list[JobStatusResponse]
    total: int
    page: int
    per_page: int


class WebhookPayload(BaseModel):
    job_id: str
    status: JobStatus
    completed_at: Optional[datetime] = None
    result_url: Optional[str] = None
    error_message: Optional[str] = None


class ErrorResponse(BaseModel):
    error: str
    details: Optional[str] = None
    job_id: Optional[str] = None


# DynamoDB Models
class JobRecord(BaseModel):
    job_id: str
    status: JobStatus
    filename: str
    provider: TranscriptionProvider
    s3_input_key: str
    s3_output_key: Optional[str] = None
    progress: float = 0.0
    created_at: datetime
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    error_message: Optional[str] = None
    webhook_url: Optional[str] = None
    file_size_mb: Optional[float] = None
    duration_minutes: Optional[float] = None
    gemini_api_key: Optional[str] = None
    segment_duration_minutes: int = 15
    
    @classmethod
    def generate_job_id(cls) -> str:
        return str(uuid.uuid4())
    
    def to_response(self, result_url: Optional[str] = None) -> JobStatusResponse:
        return JobStatusResponse(
            job_id=self.job_id,
            status=self.status,
            filename=self.filename,
            provider=self.provider,
            progress=self.progress,
            created_at=self.created_at,
            started_at=self.started_at,
            completed_at=self.completed_at,
            error_message=self.error_message,
            result_url=result_url,
            file_size_mb=self.file_size_mb,
            duration_minutes=self.duration_minutes
        )