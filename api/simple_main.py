#!/usr/bin/env python3
"""
Simplified FastAPI application for transcription API
"""
import logging
import time
import os
import tempfile
import asyncio
from datetime import datetime, timedelta
from typing import Optional, Dict, Any
from pathlib import Path

import boto3
from fastapi import FastAPI, HTTPException, Form, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel
import uvicorn

# Load environment variables
from dotenv import load_dotenv
load_dotenv()

# Configuration
AWS_REGION = os.getenv('AWS_REGION', 'us-east-1')
S3_BUCKET = os.getenv('S3_BUCKET')
DYNAMODB_TABLE = os.getenv('DYNAMODB_TABLE')
GEMINI_API_KEY = os.getenv('GEMINI_API_KEY')

if not all([S3_BUCKET, DYNAMODB_TABLE]):
    raise ValueError("S3_BUCKET and DYNAMODB_TABLE environment variables are required")

# AWS clients
s3 = boto3.client('s3', region_name=AWS_REGION)
dynamodb = boto3.resource('dynamodb', region_name=AWS_REGION)
table = dynamodb.Table(DYNAMODB_TABLE)

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Pydantic models
class UploadRequest(BaseModel):
    filename: str
    content_type: str
    provider: str = "gemini"

class UploadResponse(BaseModel):
    job_id: str
    upload_url: str
    expires_at: datetime

class ProcessRequest(BaseModel):
    job_id: str

class JobStatusResponse(BaseModel):
    job_id: str
    status: str
    filename: str
    created_at: datetime
    progress: float = 0.0
    result_url: Optional[str] = None

# FastAPI app
app = FastAPI(
    title="Transcription API",
    version="1.0.0",
    description="API para transcrição de áudio e vídeo"
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.get("/health")
async def health_check():
    return {"status": "healthy", "timestamp": datetime.utcnow().isoformat()}

@app.post("/api/v1/jobs/upload", response_model=UploadResponse)
async def create_upload_job(
    filename: str = Form(...),
    content_type: str = Form(...),
    provider: str = Form(default="gemini")
):
    """Create upload job and return presigned URL"""
    try:
        import uuid
        
        # Validate file type (accept all types for testing)
        logger.info(f"Creating job for {filename} with content_type {content_type}")
        
        # Generate job ID
        job_id = str(uuid.uuid4())
        
        # Generate presigned URL
        s3_key = f"inputs/{job_id}/{filename}"
        upload_url = s3.generate_presigned_url(
            'put_object',
            Params={
                'Bucket': S3_BUCKET,
                'Key': s3_key,
                'ContentType': content_type
            },
            ExpiresIn=3600  # 1 hour
        )
        
        # Save job to DynamoDB
        job_item = {
            'job_id': job_id,
            'status': 'pending',
            'filename': filename,
            'provider': provider,
            'created_at': datetime.utcnow().isoformat(),
            's3_input_key': s3_key,
            'progress': 0.0
        }
        
        table.put_item(Item=job_item)
        
        expires_at = datetime.utcnow() + timedelta(hours=1)
        
        return UploadResponse(
            job_id=job_id,
            upload_url=upload_url,
            expires_at=expires_at
        )
        
    except Exception as e:
        logger.error(f"Failed to create upload job: {e}")
        raise HTTPException(status_code=500, detail="Failed to create upload job")

@app.post("/api/v1/jobs/process")
async def process_job(request: ProcessRequest, background_tasks: BackgroundTasks):
    """Start processing a job"""
    try:
        # Get job from database
        response = table.get_item(Key={'job_id': request.job_id})
        if 'Item' not in response:
            raise HTTPException(status_code=404, detail="Job not found")
        
        job = response['Item']
        
        if job['status'] != 'pending':
            raise HTTPException(status_code=400, detail="Job is not in pending status")
        
        # Update status to processing
        table.update_item(
            Key={'job_id': request.job_id},
            UpdateExpression="SET #status = :status, started_at = :started_at",
            ExpressionAttributeNames={'#status': 'status'},
            ExpressionAttributeValues={
                ':status': 'processing',
                ':started_at': datetime.utcnow().isoformat()
            }
        )
        
        # Add to background processing
        background_tasks.add_task(process_transcription, request.job_id, job)
        
        return {"message": "Job processing started", "job_id": request.job_id}
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to process job: {e}")
        raise HTTPException(status_code=500, detail="Failed to start job processing")

async def process_transcription(job_id: str, job: Dict[str, Any]):
    """Background task to process transcription"""
    try:
        logger.info(f"Processing job {job_id}")
        
        # Update progress
        update_progress(job_id, 10.0)
        
        # Download file from S3
        s3_key = job['s3_input_key']
        filename = job['filename']
        
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            input_file = temp_path / filename
            
            # Download input file
            logger.info(f"Downloading {s3_key}")
            s3.download_file(S3_BUCKET, s3_key, str(input_file))
            update_progress(job_id, 30.0)
            
            # Setup transcription environment
            work_dir = temp_path / "transcription"
            work_dir.mkdir()
            
            # Create directory structure like processar_completo.py expects
            (work_dir / "arquivo").mkdir()
            (work_dir / "mp3").mkdir() 
            (work_dir / "trascricao").mkdir()
            
            # Copy file to expected location
            import shutil
            shutil.copy2(input_file, work_dir / "arquivo" / filename)
            
            # Create .env file
            env_content = f"""
TRANSCRIPTION_PROVIDER={job.get('provider', 'gemini')}
GEMINI_API_KEY={GEMINI_API_KEY}
SEGMENT_DURATION_MINUTES=15
MAX_RETRIES=15
RETRY_DELAY=5
BACKOFF_MAX=300
WHISPER_MODEL=base
WHISPER_LANGUAGE=pt
GEMINI_MODELS=gemini-2.0-flash-exp,gemini-1.5-pro,gemini-1.5-flash
"""
            (work_dir / ".env").write_text(env_content.strip())
            
            update_progress(job_id, 50.0)
            
            # Import and run the transcription pipeline
            import sys
            sys.path.append(str(Path.cwd()))
            
            from processar_completo import run_pipeline, RuntimePaths
            
            # Setup paths
            paths = RuntimePaths(
                base_dir=work_dir,
                source_dir=work_dir / "arquivo",
                segments_dir=work_dir / "mp3", 
                output_dir=work_dir / "trascricao",
                env_file=work_dir / ".env"
            )
            
            # Progress logger
            def progress_logger(message: str):
                logger.info(f"[{job_id}] {message}")
                
                # Extract progress if possible
                progress = 50.0
                if "Processando arquivo" in message and "/" in message:
                    try:
                        parts = message.split()
                        for part in parts:
                            if "/" in part:
                                current, total = part.split("/")
                                progress = 50 + (int(current) / int(total)) * 40
                                break
                    except:
                        pass
                
                update_progress(job_id, progress)
            
            # Run transcription
            logger.info(f"Running transcription pipeline for job {job_id}")
            output_path = run_pipeline(
                logger=progress_logger,
                stop_event=None,
                paths=paths
            )
            
            update_progress(job_id, 90.0)
            
            # Upload result to S3
            result_s3_key = f"outputs/{job_id}/{output_path.name}"
            logger.info(f"Uploading result to {result_s3_key}")
            s3.upload_file(str(output_path), S3_BUCKET, result_s3_key)
            
            # Update job as completed
            table.update_item(
                Key={'job_id': job_id},
                UpdateExpression="SET #status = :status, completed_at = :completed_at, progress = :progress, s3_output_key = :output_key",
                ExpressionAttributeNames={'#status': 'status'},
                ExpressionAttributeValues={
                    ':status': 'completed',
                    ':completed_at': datetime.utcnow().isoformat(),
                    ':progress': 100.0,
                    ':output_key': result_s3_key
                }
            )
            
            logger.info(f"Job {job_id} completed successfully")
            
    except Exception as e:
        logger.error(f"Job {job_id} failed: {e}", exc_info=True)
        
        # Update job as failed
        table.update_item(
            Key={'job_id': job_id},
            UpdateExpression="SET #status = :status, completed_at = :completed_at, error_message = :error",
            ExpressionAttributeNames={'#status': 'status'},
            ExpressionAttributeValues={
                ':status': 'failed',
                ':completed_at': datetime.utcnow().isoformat(),
                ':error': str(e)
            }
        )

def update_progress(job_id: str, progress: float):
    """Update job progress"""
    try:
        table.update_item(
            Key={'job_id': job_id},
            UpdateExpression="SET progress = :progress",
            ExpressionAttributeValues={':progress': progress}
        )
    except Exception as e:
        logger.warning(f"Failed to update progress for {job_id}: {e}")

@app.get("/api/v1/jobs/{job_id}", response_model=JobStatusResponse)
async def get_job_status(job_id: str):
    """Get job status"""
    try:
        response = table.get_item(Key={'job_id': job_id})
        if 'Item' not in response:
            raise HTTPException(status_code=404, detail="Job not found")
        
        job = response['Item']
        
        # Get download URL if completed
        result_url = None
        if job['status'] == 'completed' and job.get('s3_output_key'):
            result_url = s3.generate_presigned_url(
                'get_object',
                Params={
                    'Bucket': S3_BUCKET,
                    'Key': job['s3_output_key']
                },
                ExpiresIn=86400  # 24 hours
            )
        
        return JobStatusResponse(
            job_id=job['job_id'],
            status=job['status'],
            filename=job['filename'],
            created_at=datetime.fromisoformat(job['created_at']),
            progress=job.get('progress', 0.0),
            result_url=result_url
        )
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to get job status: {e}")
        raise HTTPException(status_code=500, detail="Failed to get job status")

@app.get("/api/v1/jobs/{job_id}/download")
async def download_result(job_id: str):
    """Get download URL for result"""
    try:
        response = table.get_item(Key={'job_id': job_id})
        if 'Item' not in response:
            raise HTTPException(status_code=404, detail="Job not found")
        
        job = response['Item']
        
        if job['status'] != 'completed' or not job.get('s3_output_key'):
            raise HTTPException(status_code=404, detail="Job not completed or file not found")
        
        download_url = s3.generate_presigned_url(
            'get_object',
            Params={
                'Bucket': S3_BUCKET,
                'Key': job['s3_output_key']
            },
            ExpiresIn=86400  # 24 hours
        )
        
        return {"download_url": download_url, "expires_in_hours": 24}
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to get download URL: {e}")
        raise HTTPException(status_code=500, detail="Failed to get download URL")

@app.get("/")
async def root():
    return {"message": "Transcription API", "docs": "/docs"}

if __name__ == "__main__":
    uvicorn.run(
        "simple_main:app",
        host="0.0.0.0",
        port=8000,
        reload=True,
        log_level="info"
    )