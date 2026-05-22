import asyncio
import httpx
import logging
from datetime import datetime, timedelta
from typing import Optional, Dict, Any
from pathlib import Path

from ..config import settings
from ..models import JobRecord, JobStatus, TranscriptionProvider, WebhookPayload
from .aws_service import AWSService

logger = logging.getLogger(__name__)


class TranscriptionService:
    def __init__(self):
        self.aws = AWSService()
    
    async def create_upload_job(self, filename: str, content_type: str, 
                              provider: TranscriptionProvider,
                              webhook_url: Optional[str] = None) -> tuple[JobRecord, str]:
        """Create new transcription job and return presigned upload URL"""
        
        # Generate job
        job = JobRecord(
            job_id=JobRecord.generate_job_id(),
            status=JobStatus.PENDING,
            filename=filename,
            provider=provider,
            s3_input_key="",  # Will be set after upload
            created_at=datetime.utcnow(),
            webhook_url=webhook_url
        )
        
        # Generate presigned URL
        upload_url = self.aws.generate_presigned_upload_url(
            job.job_id, filename, content_type
        )
        
        # Save job to database
        job.s3_input_key = f"inputs/{job.job_id}/{filename}"
        self.aws.create_job(job)
        
        logger.info(f"Created job {job.job_id} for file {filename}")
        return job, upload_url
    
    async def process_job(self, job_id: str, gemini_api_key: Optional[str] = None,
                         segment_duration: int = 15) -> bool:
        """Start processing a transcription job"""
        
        # Get job
        job = self.aws.get_job(job_id)
        if not job:
            raise ValueError(f"Job {job_id} not found")
        
        if job.status != JobStatus.PENDING:
            raise ValueError(f"Job {job_id} is not in pending status")
        
        # Check if file was uploaded
        file_info = self.aws.get_file_info(job_id, job.filename)
        if not file_info:
            raise ValueError(f"File not uploaded for job {job_id}")
        
        # Update job with file info
        file_size_mb = file_info['size_bytes'] / (1024 * 1024)
        await self._update_job_file_info(job, file_size_mb)
        
        # Determine processing method based on file size
        if file_size_mb < 100:  # Small files use Lambda
            return await self._process_with_lambda(job, gemini_api_key, segment_duration)
        else:  # Large files use ECS
            return await self._process_with_ecs(job, gemini_api_key, segment_duration)
    
    async def _update_job_file_info(self, job: JobRecord, file_size_mb: float):
        """Update job with file information"""
        # Estimate duration (rough estimation: 1MB ≈ 1 minute for audio)
        estimated_duration = file_size_mb * 0.8  # Conservative estimate
        
        self.aws.update_job_status(
            job.job_id,
            JobStatus.PENDING,
            file_size_mb=file_size_mb,
            duration_minutes=estimated_duration
        )
    
    async def _process_with_lambda(self, job: JobRecord, gemini_api_key: Optional[str],
                                 segment_duration: int) -> bool:
        """Process small files with Lambda"""
        try:
            # Update status to processing
            self.aws.update_job_status(job.job_id, JobStatus.PROCESSING)
            
            # Add to SQS queue for Lambda processing
            self.aws.enqueue_job(job.job_id, priority=1)  # Higher priority for small files
            
            logger.info(f"Queued job {job.job_id} for Lambda processing")
            return True
        except Exception as e:
            logger.error(f"Failed to process job {job.job_id} with Lambda: {e}")
            self.aws.update_job_status(
                job.job_id, 
                JobStatus.FAILED,
                error_message=str(e)
            )
            await self._send_webhook(job, JobStatus.FAILED, error_message=str(e))
            return False
    
    async def _process_with_ecs(self, job: JobRecord, gemini_api_key: Optional[str],
                              segment_duration: int) -> bool:
        """Process large files with ECS Fargate"""
        try:
            # Update status to processing
            self.aws.update_job_status(job.job_id, JobStatus.PROCESSING)
            
            # Prepare environment variables for ECS task
            environment = {
                'JOB_ID': job.job_id,
                'S3_BUCKET': settings.s3_bucket,
                'DYNAMODB_TABLE': settings.dynamodb_table,
                'TRANSCRIPTION_PROVIDER': job.provider.value,
                'SEGMENT_DURATION_MINUTES': str(segment_duration),
                'AWS_REGION': settings.aws_region
            }
            
            if gemini_api_key and job.provider == TranscriptionProvider.GEMINI:
                environment['GEMINI_API_KEY'] = gemini_api_key
            
            # Start ECS task
            task_arn = self.aws.start_transcription_task(job.job_id, environment)
            
            logger.info(f"Started ECS task for job {job.job_id}: {task_arn}")
            return True
        except Exception as e:
            logger.error(f"Failed to process job {job.job_id} with ECS: {e}")
            self.aws.update_job_status(
                job.job_id,
                JobStatus.FAILED, 
                error_message=str(e)
            )
            await self._send_webhook(job, JobStatus.FAILED, error_message=str(e))
            return False
    
    async def get_job_status(self, job_id: str) -> Optional[JobRecord]:
        """Get job status with download URL if completed"""
        job = self.aws.get_job(job_id)
        if not job:
            return None
        
        return job
    
    async def get_download_url(self, job_id: str) -> Optional[str]:
        """Get presigned download URL for completed job"""
        job = self.aws.get_job(job_id)
        if not job or job.status != JobStatus.COMPLETED:
            return None
        
        return self.aws.generate_presigned_download_url(job_id, job.filename)
    
    async def cancel_job(self, job_id: str) -> bool:
        """Cancel a running job"""
        job = self.aws.get_job(job_id)
        if not job:
            return False
        
        if job.status in [JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELLED]:
            return False
        
        try:
            # Stop ECS task if running
            if job.status == JobStatus.PROCESSING:
                self.aws.stop_transcription_task(job_id)
            
            # Update status
            self.aws.update_job_status(job_id, JobStatus.CANCELLED)
            
            # Send webhook
            await self._send_webhook(job, JobStatus.CANCELLED)
            
            logger.info(f"Cancelled job {job_id}")
            return True
        except Exception as e:
            logger.error(f"Failed to cancel job {job_id}: {e}")
            return False
    
    async def delete_job(self, job_id: str) -> bool:
        """Delete job and all associated files"""
        try:
            # Delete files from S3
            self.aws.delete_job_files(job_id)
            
            # Delete job record
            self.aws.delete_job(job_id)
            
            logger.info(f"Deleted job {job_id}")
            return True
        except Exception as e:
            logger.error(f"Failed to delete job {job_id}: {e}")
            return False
    
    async def list_jobs(self, limit: int = 50, page: int = 1) -> Dict[str, Any]:
        """List jobs with pagination"""
        try:
            offset = (page - 1) * limit
            result = self.aws.list_jobs(limit=limit)
            
            # Add download URLs for completed jobs
            jobs_with_urls = []
            for job in result['jobs']:
                download_url = None
                if job.status == JobStatus.COMPLETED:
                    download_url = await self.get_download_url(job.job_id)
                
                job_response = job.to_response(download_url)
                jobs_with_urls.append(job_response)
            
            return {
                'jobs': jobs_with_urls,
                'total': len(jobs_with_urls),  # This is an approximation
                'page': page,
                'per_page': limit
            }
        except Exception as e:
            logger.error(f"Failed to list jobs: {e}")
            raise
    
    async def _send_webhook(self, job: JobRecord, status: JobStatus, 
                          error_message: Optional[str] = None):
        """Send webhook notification for job completion"""
        if not job.webhook_url:
            return
        
        try:
            payload = WebhookPayload(
                job_id=job.job_id,
                status=status,
                error_message=error_message
            )
            
            if status == JobStatus.COMPLETED:
                payload.completed_at = datetime.utcnow()
                payload.result_url = await self.get_download_url(job.job_id)
            
            async with httpx.AsyncClient(timeout=settings.webhook_timeout_seconds) as client:
                for attempt in range(settings.webhook_retry_attempts):
                    try:
                        response = await client.post(
                            job.webhook_url,
                            json=payload.dict(),
                            headers={'Content-Type': 'application/json'}
                        )
                        
                        if response.status_code < 400:
                            logger.info(f"Webhook sent successfully for job {job.job_id}")
                            return
                        else:
                            logger.warning(f"Webhook failed with status {response.status_code} for job {job.job_id}")
                    except Exception as e:
                        logger.warning(f"Webhook attempt {attempt + 1} failed for job {job.job_id}: {e}")
                        if attempt < settings.webhook_retry_attempts - 1:
                            await asyncio.sleep(2 ** attempt)  # Exponential backoff
            
            logger.error(f"All webhook attempts failed for job {job.job_id}")
        except Exception as e:
            logger.error(f"Failed to send webhook for job {job.job_id}: {e}")
    
    async def cleanup_old_jobs(self, days: int = 30):
        """Clean up jobs older than specified days"""
        try:
            cutoff_date = datetime.utcnow() - timedelta(days=days)
            
            # This is a simplified version - in production you'd want to use DynamoDB TTL
            # or implement a proper pagination through all jobs
            result = self.aws.list_jobs(limit=1000)
            
            deleted_count = 0
            for job in result['jobs']:
                if job.created_at < cutoff_date:
                    await self.delete_job(job.job_id)
                    deleted_count += 1
            
            logger.info(f"Cleaned up {deleted_count} old jobs")
            return deleted_count
        except Exception as e:
            logger.error(f"Failed to cleanup old jobs: {e}")
            return 0