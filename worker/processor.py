#!/usr/bin/env python3
"""
Transcription processor worker for ECS/Lambda
Processes jobs from SQS queue using the existing transcription logic
"""
import os
import sys
import json
import logging
import asyncio
import tempfile
from pathlib import Path
from typing import Optional, Dict, Any
import boto3
from datetime import datetime

# Add the parent directory to path to import processar_completo
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from processar_completo import (
    PipelineContext, RuntimePaths, PipelineSettings,
    run_pipeline, ProcessingCancelled, HardQuotaExceeded,
    get_runtime_paths, ensure_runtime_dirs
)

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)


class TranscriptionProcessor:
    def __init__(self):
        self.aws_region = os.getenv('AWS_REGION', 'us-east-1')
        self.s3_bucket = os.getenv('S3_BUCKET')
        self.dynamodb_table = os.getenv('DYNAMODB_TABLE')
        self.sqs_queue_url = os.getenv('SQS_QUEUE_URL')
        
        if not all([self.s3_bucket, self.dynamodb_table]):
            raise ValueError("S3_BUCKET and DYNAMODB_TABLE environment variables are required")
        
        # Initialize AWS clients
        self.s3 = boto3.client('s3', region_name=self.aws_region)
        self.dynamodb = boto3.resource('dynamodb', region_name=self.aws_region)
        self.sqs = boto3.client('sqs', region_name=self.aws_region)
        
        self.table = self.dynamodb.Table(self.dynamodb_table)
        
        # Create temporary working directory
        self.work_dir = Path(tempfile.mkdtemp(prefix='transcription_'))
        logger.info(f"Working directory: {self.work_dir}")
    
    def update_job_status(self, job_id: str, status: str, **kwargs):
        """Update job status in DynamoDB"""
        try:
            update_expression = "SET #status = :status, #updated_at = :updated_at"
            expression_values = {
                ':status': status,
                ':updated_at': datetime.utcnow().isoformat()
            }
            expression_names = {'#status': 'status', '#updated_at': 'updated_at'}
            
            # Add timestamp based on status
            now = datetime.utcnow().isoformat()
            if status == 'processing' and 'started_at' not in kwargs:
                kwargs['started_at'] = now
            elif status in ['completed', 'failed', 'cancelled']:
                kwargs['completed_at'] = now
            
            # Add other fields
            for key, value in kwargs.items():
                if value is not None:
                    attr_name = f"#{key}"
                    attr_value = f":{key}"
                    update_expression += f", {attr_name} = {attr_value}"
                    expression_names[attr_name] = key
                    expression_values[attr_value] = value
            
            self.table.update_item(
                Key={'job_id': job_id},
                UpdateExpression=update_expression,
                ExpressionAttributeNames=expression_names,
                ExpressionAttributeValues=expression_values
            )
            logger.info(f"Updated job {job_id} status to {status}")
        except Exception as e:
            logger.error(f"Failed to update job status: {e}")
            raise
    
    def download_input_file(self, job_id: str, filename: str) -> Path:
        """Download input file from S3"""
        s3_key = f"inputs/{job_id}/{filename}"
        local_path = self.work_dir / "arquivo" / filename
        local_path.parent.mkdir(parents=True, exist_ok=True)
        
        try:
            logger.info(f"Downloading {s3_key} from S3...")
            self.s3.download_file(self.s3_bucket, s3_key, str(local_path))
            logger.info(f"Downloaded to {local_path}")
            return local_path
        except Exception as e:
            logger.error(f"Failed to download input file: {e}")
            raise
    
    def upload_output_file(self, job_id: str, local_path: Path) -> str:
        """Upload transcription result to S3"""
        s3_key = f"outputs/{job_id}/{local_path.name}"
        
        try:
            logger.info(f"Uploading {local_path} to S3...")
            self.s3.upload_file(str(local_path), self.s3_bucket, s3_key)
            logger.info(f"Uploaded to {s3_key}")
            return s3_key
        except Exception as e:
            logger.error(f"Failed to upload output file: {e}")
            raise
    
    def setup_runtime_environment(self, job_config: Dict[str, Any]) -> tuple[RuntimePaths, PipelineSettings]:
        """Setup runtime environment for transcription"""
        # Create runtime paths in working directory
        paths = RuntimePaths(
            base_dir=self.work_dir,
            source_dir=self.work_dir / "arquivo",
            segments_dir=self.work_dir / "mp3",
            output_dir=self.work_dir / "trascricao",
            env_file=self.work_dir / ".env"
        )
        
        # Ensure directories exist
        ensure_runtime_dirs(paths)
        
        # Create settings from job configuration
        provider = job_config.get('provider', 'gemini')
        gemini_api_key = job_config.get('gemini_api_key', '')
        segment_duration = int(job_config.get('segment_duration_minutes', 15))
        
        # Create temporary .env file
        env_content = f"""
TRANSCRIPTION_PROVIDER={provider}
GEMINI_API_KEY={gemini_api_key}
SEGMENT_DURATION_MINUTES={segment_duration}
MAX_RETRIES=15
RETRY_DELAY=5
BACKOFF_MAX=300
WHISPER_MODEL=base
WHISPER_LANGUAGE=pt
GEMINI_MODELS=gemini-2.0-flash-thinking-exp,gemini-2.0-flash-exp,gemini-1.5-pro,gemini-1.5-flash
"""
        paths.env_file.write_text(env_content.strip())
        
        # Load settings
        from processar_completo import load_settings
        settings = load_settings(paths.env_file)
        
        return paths, settings
    
    def get_job_from_db(self, job_id: str) -> Optional[Dict[str, Any]]:
        """Get job details from DynamoDB"""
        try:
            response = self.table.get_item(Key={'job_id': job_id})
            return response.get('Item')
        except Exception as e:
            logger.error(f"Failed to get job from database: {e}")
            return None
    
    def process_job(self, job_id: str) -> bool:
        """Process a single transcription job"""
        logger.info(f"Processing job {job_id}")
        
        try:
            # Get job details from database
            job = self.get_job_from_db(job_id)
            if not job:
                logger.error(f"Job {job_id} not found in database")
                return False
            
            # Update status to processing
            self.update_job_status(job_id, 'processing', progress=0.0)
            
            # Download input file
            filename = job['filename']
            input_file = self.download_input_file(job_id, filename)
            
            # Setup runtime environment
            job_config = {
                'provider': job.get('provider', 'gemini'),
                'gemini_api_key': job.get('gemini_api_key', ''),
                'segment_duration_minutes': job.get('segment_duration_minutes', 15)
            }
            
            paths, settings = self.setup_runtime_environment(job_config)
            
            # Create progress logger that updates DynamoDB
            def progress_logger(message: str):
                logger.info(message)
                
                # Extract progress from message if possible
                progress = 0.0
                if "Processando arquivo" in message and "/" in message:
                    try:
                        parts = message.split()
                        for part in parts:
                            if "/" in part:
                                current, total = part.split("/")
                                progress = (int(current) / int(total)) * 100
                                break
                    except:
                        pass
                
                # Update progress in database
                try:
                    self.update_job_status(job_id, 'processing', progress=progress)
                except:
                    pass  # Don't fail the job if progress update fails
            
            # Run transcription pipeline
            logger.info("Starting transcription pipeline...")
            output_path = run_pipeline(
                logger=progress_logger,
                stop_event=None,
                paths=paths
            )
            
            # Upload result to S3
            s3_output_key = self.upload_output_file(job_id, output_path)
            
            # Update job as completed
            self.update_job_status(
                job_id, 
                'completed',
                progress=100.0,
                s3_output_key=s3_output_key
            )
            
            logger.info(f"Job {job_id} completed successfully")
            return True
            
        except ProcessingCancelled as e:
            logger.info(f"Job {job_id} was cancelled: {e}")
            self.update_job_status(job_id, 'cancelled', error_message=str(e))
            return False
            
        except HardQuotaExceeded as e:
            logger.error(f"Hard quota exceeded for job {job_id}: {e}")
            self.update_job_status(job_id, 'failed', error_message=str(e))
            return False
            
        except Exception as e:
            logger.error(f"Job {job_id} failed: {e}", exc_info=True)
            self.update_job_status(job_id, 'failed', error_message=str(e))
            return False
        
        finally:
            # Cleanup working directory
            try:
                import shutil
                shutil.rmtree(self.work_dir, ignore_errors=True)
                logger.info("Cleaned up working directory")
            except:
                logger.warning("Failed to cleanup working directory")
    
    def receive_job_from_queue(self) -> Optional[tuple[str, str]]:
        """Receive a job from SQS queue"""
        if not self.sqs_queue_url:
            return None
        
        try:
            response = self.sqs.receive_message(
                QueueUrl=self.sqs_queue_url,
                MaxNumberOfMessages=1,
                VisibilityTimeoutSeconds=900,  # 15 minutes
                WaitTimeSeconds=20  # Long polling
            )
            
            messages = response.get('Messages', [])
            if not messages:
                return None
            
            message = messages[0]
            body = json.loads(message['Body'])
            job_id = body['job_id']
            receipt_handle = message['ReceiptHandle']
            
            logger.info(f"Received job {job_id} from queue")
            return job_id, receipt_handle
            
        except Exception as e:
            logger.error(f"Failed to receive message from queue: {e}")
            return None
    
    def delete_message_from_queue(self, receipt_handle: str):
        """Delete processed message from queue"""
        if not self.sqs_queue_url:
            return
        
        try:
            self.sqs.delete_message(
                QueueUrl=self.sqs_queue_url,
                ReceiptHandle=receipt_handle
            )
            logger.info("Deleted message from queue")
        except Exception as e:
            logger.error(f"Failed to delete message from queue: {e}")
    
    def run_worker(self):
        """Main worker loop"""
        logger.info("Starting transcription worker...")
        
        while True:
            try:
                # Receive job from queue
                result = self.receive_job_from_queue()
                if not result:
                    logger.info("No jobs in queue, waiting...")
                    continue
                
                job_id, receipt_handle = result
                
                # Process the job
                success = self.process_job(job_id)
                
                # Delete message from queue if processing was successful or failed
                # (don't delete if cancelled, so it can be retried)
                job = self.get_job_from_db(job_id)
                if job and job.get('status') != 'cancelled':
                    self.delete_message_from_queue(receipt_handle)
                
            except KeyboardInterrupt:
                logger.info("Worker interrupted by user")
                break
            except Exception as e:
                logger.error(f"Unexpected error in worker loop: {e}", exc_info=True)
                # Continue processing other jobs
                continue
        
        logger.info("Worker stopped")


def lambda_handler(event, context):
    """Lambda function handler for processing single jobs"""
    try:
        # Extract job ID from event
        job_id = None
        
        if 'Records' in event:
            # SQS trigger
            for record in event['Records']:
                body = json.loads(record['body'])
                job_id = body.get('job_id')
                break
        else:
            # Direct invocation
            job_id = event.get('job_id')
        
        if not job_id:
            logger.error("No job_id found in event")
            return {'statusCode': 400, 'body': 'Missing job_id'}
        
        # Process the job
        processor = TranscriptionProcessor()
        success = processor.process_job(job_id)
        
        return {
            'statusCode': 200 if success else 500,
            'body': json.dumps({
                'job_id': job_id,
                'success': success
            })
        }
        
    except Exception as e:
        logger.error(f"Lambda handler failed: {e}", exc_info=True)
        return {
            'statusCode': 500,
            'body': json.dumps({'error': str(e)})
        }


def main():
    """Main function for ECS container"""
    # Check if running as Lambda or ECS
    if os.getenv('AWS_LAMBDA_FUNCTION_NAME'):
        logger.info("Running in Lambda mode")
        return  # Lambda will call lambda_handler
    
    # Running as ECS container
    job_id = os.getenv('JOB_ID')
    
    if job_id:
        # Process single job (ECS task mode)
        logger.info(f"Processing single job: {job_id}")
        processor = TranscriptionProcessor()
        success = processor.process_job(job_id)
        sys.exit(0 if success else 1)
    else:
        # Run as continuous worker (ECS service mode)
        processor = TranscriptionProcessor()
        processor.run_worker()


if __name__ == "__main__":
    main()