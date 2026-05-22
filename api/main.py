import logging
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import Optional

from fastapi import FastAPI, HTTPException, UploadFile, File, Form, Query, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
import uvicorn

from .config import settings, load_environment_config
from .models import (
    UploadRequest, UploadResponse, ProcessRequest, JobStatusResponse,
    JobListResponse, ErrorResponse, JobStatus, TranscriptionProvider
)
from .services.transcription_service import TranscriptionService

# Configure logging
logging.basicConfig(
    level=getattr(logging, settings.log_level),
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# Load environment-specific configuration
load_environment_config()

# Global service instances
transcription_service = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan manager"""
    global transcription_service
    
    # Startup
    logger.info("Starting Transcription API...")
    transcription_service = TranscriptionService()
    logger.info("Transcription API started successfully")
    
    yield
    
    # Shutdown
    logger.info("Shutting down Transcription API...")
    logger.info("Transcription API shutdown complete")


# Create FastAPI application
app = FastAPI(
    title=settings.api_title,
    version=settings.api_version,
    description="API para transcrição de áudio e vídeo usando Gemini e Whisper",
    lifespan=lifespan
)

# Add CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def add_process_time_header(request, call_next):
    """Add process time header to responses"""
    start_time = time.time()
    response = await call_next(request)
    process_time = time.time() - start_time
    response.headers["X-Process-Time"] = str(process_time)
    return response


@app.exception_handler(Exception)
async def global_exception_handler(request, exc: Exception):
    """Global exception handler"""
    logger.error(f"Unhandled exception: {exc}", exc_info=True)
    return JSONResponse(
        status_code=500,
        content=ErrorResponse(
            error="Internal server error",
            details=str(exc) if settings.enable_debug else "An unexpected error occurred"
        ).dict()
    )


# Health check endpoints
@app.get("/health")
async def health_check():
    """Health check endpoint"""
    return {
        "status": "healthy",
        "timestamp": datetime.utcnow().isoformat(),
        "version": settings.api_version
    }


@app.get("/health/ready")
async def readiness_check():
    """Readiness check endpoint"""
    try:
        # Test AWS connectivity
        job = await transcription_service.get_job_status("test")
        return {
            "status": "ready",
            "timestamp": datetime.utcnow().isoformat(),
            "services": {
                "aws": "connected",
                "dynamodb": "connected",
                "s3": "connected",
                "sqs": "connected"
            }
        }
    except Exception as e:
        logger.error(f"Readiness check failed: {e}")
        raise HTTPException(
            status_code=503,
            detail="Service not ready"
        )


# API endpoints
@app.post("/api/v1/jobs/upload", response_model=UploadResponse)
async def create_upload_job(
    filename: str = Form(...),
    content_type: str = Form(...),
    provider: TranscriptionProvider = Form(default=TranscriptionProvider.GEMINI),
    webhook_url: Optional[str] = Form(None)
):
    """Create new transcription job and get presigned upload URL"""
    try:
        # Validate file type
        allowed_types = [
            'video/mp4', 'video/avi', 'video/mov', 'video/mkv', 'video/wmv',
            'video/flv', 'video/webm', 'video/quicktime', 'video/3gpp',
            'audio/mp3', 'audio/mpeg', 'audio/wav', 'audio/mp4', 'audio/aac',
            'audio/flac', 'audio/ogg'
        ]
        
        if content_type not in allowed_types:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported file type: {content_type}"
            )
        
        # Create job
        job, upload_url = await transcription_service.create_upload_job(
            filename=filename,
            content_type=content_type,
            provider=provider,
            webhook_url=webhook_url
        )
        
        expires_at = datetime.utcnow() + timedelta(minutes=settings.upload_url_expires_minutes)
        
        return UploadResponse(
            job_id=job.job_id,
            upload_url=upload_url,
            expires_at=expires_at,
            max_size_mb=settings.max_file_size_mb
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to create upload job: {e}")
        raise HTTPException(
            status_code=500,
            detail="Failed to create upload job"
        )


@app.post("/api/v1/jobs/process")
async def process_job(request: ProcessRequest):
    """Start processing a transcription job"""
    try:
        success = await transcription_service.process_job(
            job_id=request.job_id,
            gemini_api_key=request.gemini_api_key,
            segment_duration=request.segment_duration_minutes
        )
        
        if not success:
            raise HTTPException(
                status_code=400,
                detail="Failed to start job processing"
            )
        
        return {"message": "Job processing started", "job_id": request.job_id}
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Failed to process job {request.job_id}: {e}")
        raise HTTPException(
            status_code=500,
            detail="Failed to start job processing"
        )


@app.get("/api/v1/jobs/{job_id}", response_model=JobStatusResponse)
async def get_job_status(job_id: str):
    """Get job status and progress"""
    try:
        job = await transcription_service.get_job_status(job_id)
        if not job:
            raise HTTPException(
                status_code=404,
                detail="Job not found"
            )
        
        # Get download URL if completed
        download_url = None
        if job.status == JobStatus.COMPLETED:
            download_url = await transcription_service.get_download_url(job_id)
        
        return job.to_response(download_url)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to get job status {job_id}: {e}")
        raise HTTPException(
            status_code=500,
            detail="Failed to get job status"
        )


@app.get("/api/v1/jobs", response_model=JobListResponse)
async def list_jobs(
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=100)
):
    """List all jobs with pagination"""
    try:
        result = await transcription_service.list_jobs(limit=per_page, page=page)
        return JobListResponse(**result)
    except Exception as e:
        logger.error(f"Failed to list jobs: {e}")
        raise HTTPException(
            status_code=500,
            detail="Failed to list jobs"
        )


@app.get("/api/v1/jobs/{job_id}/download")
async def download_result(job_id: str):
    """Get download URL for transcription result"""
    try:
        download_url = await transcription_service.get_download_url(job_id)
        if not download_url:
            raise HTTPException(
                status_code=404,
                detail="Job not completed or file not found"
            )
        
        return {"download_url": download_url, "expires_in_minutes": settings.download_url_expires_minutes}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to get download URL for job {job_id}: {e}")
        raise HTTPException(
            status_code=500,
            detail="Failed to get download URL"
        )


@app.delete("/api/v1/jobs/{job_id}")
async def cancel_job(job_id: str):
    """Cancel a running job"""
    try:
        success = await transcription_service.cancel_job(job_id)
        if not success:
            raise HTTPException(
                status_code=400,
                detail="Job cannot be cancelled (already completed, failed, or not found)"
            )
        
        return {"message": "Job cancelled successfully", "job_id": job_id}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to cancel job {job_id}: {e}")
        raise HTTPException(
            status_code=500,
            detail="Failed to cancel job"
        )


@app.delete("/api/v1/jobs/{job_id}/delete")
async def delete_job(job_id: str):
    """Delete job and all associated files"""
    try:
        success = await transcription_service.delete_job(job_id)
        if not success:
            raise HTTPException(
                status_code=404,
                detail="Job not found"
            )
        
        return {"message": "Job deleted successfully", "job_id": job_id}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to delete job {job_id}: {e}")
        raise HTTPException(
            status_code=500,
            detail="Failed to delete job"
        )


# Background tasks
@app.post("/api/v1/admin/cleanup")
async def cleanup_old_jobs(
    background_tasks: BackgroundTasks,
    days: int = Query(30, ge=1, le=365)
):
    """Cleanup jobs older than specified days (admin endpoint)"""
    try:
        background_tasks.add_task(transcription_service.cleanup_old_jobs, days)
        return {"message": f"Cleanup task started for jobs older than {days} days"}
    except Exception as e:
        logger.error(f"Failed to start cleanup task: {e}")
        raise HTTPException(
            status_code=500,
            detail="Failed to start cleanup task"
        )


# Development/debugging endpoints
if settings.enable_debug:
    @app.get("/api/v1/debug/config")
    async def get_config():
        """Get current configuration (debug only)"""
        return {
            "environment": "development" if settings.enable_debug else "production",
            "aws_region": settings.aws_region,
            "s3_bucket": settings.s3_bucket,
            "max_file_size_mb": settings.max_file_size_mb,
            "cors_origins": settings.cors_origins,
            "log_level": settings.log_level
        }


if __name__ == "__main__":
    uvicorn.run(
        "api.main:app",
        host="0.0.0.0",
        port=8000,
        reload=settings.enable_debug,
        log_level=settings.log_level.lower()
    )