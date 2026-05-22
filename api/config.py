import os
from typing import Optional, List
from pydantic_settings import BaseSettings
from pydantic import Field


class Settings(BaseSettings):
    # AWS Configuration
    aws_region: str = "us-east-1"
    s3_bucket: str = "transcription-api-bucket"
    dynamodb_table: str = "transcription-jobs"
    sqs_queue_name: str = "transcription-queue"
    ecs_cluster_name: str = "transcription-cluster"
    ecs_task_definition: str = "transcription-processor"
    
    # API Configuration
    api_title: str = "Transcription API"
    api_version: str = "1.0.0"
    cors_origins: List[str] = Field(default=["*"])
    max_file_size_mb: int = 1024
    upload_url_expires_minutes: int = 60
    download_url_expires_minutes: int = 1440  # 24 hours
    
    # Processing Configuration
    max_concurrent_jobs: int = 10
    job_timeout_minutes: int = 360  # 6 hours
    segment_duration_minutes: int = 15
    
    # Redis Configuration (for Celery)
    redis_url: str = "redis://localhost:6379/0"
    
    # Webhook Configuration
    webhook_timeout_seconds: int = 30
    webhook_retry_attempts: int = 3
    
    # Monitoring
    log_level: str = "INFO"
    enable_debug: bool = False
    
    class Config:
        env_file = ".env"
        case_sensitive = False


# Global settings instance
settings = Settings()


def get_s3_input_key(job_id: str, filename: str) -> str:
    """Generate S3 key for input file"""
    return f"inputs/{job_id}/{filename}"


def get_s3_output_key(job_id: str, filename: str) -> str:
    """Generate S3 key for output file"""
    base_name = filename.rsplit('.', 1)[0]
    return f"outputs/{job_id}/{base_name}_transcription.docx"


def get_s3_segments_prefix(job_id: str) -> str:
    """Generate S3 prefix for audio segments"""
    return f"segments/{job_id}/"


def get_ecs_task_name(job_id: str) -> str:
    """Generate ECS task name"""
    return f"transcription-{job_id}"


# Environment-specific configurations
DEVELOPMENT = {
    "s3_bucket": "transcription-api-dev",
    "enable_debug": True,
    "log_level": "DEBUG"
}

PRODUCTION = {
    "s3_bucket": "transcription-api-prod",
    "enable_debug": False,
    "log_level": "WARNING",
    "cors_origins": ["https://yourdomain.com"]
}


def load_environment_config():
    """Load environment-specific configuration"""
    env = os.getenv("ENVIRONMENT", "development").lower()
    
    if env == "production":
        for key, value in PRODUCTION.items():
            setattr(settings, key, value)
    elif env == "development":
        for key, value in DEVELOPMENT.items():
            setattr(settings, key, value)
    
    return settings