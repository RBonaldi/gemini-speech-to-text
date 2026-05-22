"""
Lambda function for processing small transcription jobs
"""
import json
import logging
import os
import tempfile
import boto3
from pathlib import Path
from datetime import datetime
from typing import Optional, Dict, Any

# Configure logging
logger = logging.getLogger()
logger.setLevel(logging.INFO)

# Initialize AWS clients
s3 = boto3.client('s3')
dynamodb = boto3.resource('dynamodb')
sqs = boto3.client('sqs')

# Environment variables
S3_BUCKET = os.environ['S3_BUCKET']
DYNAMODB_TABLE = os.environ['DYNAMODB_TABLE']
SQS_QUEUE_URL = os.environ.get('SQS_QUEUE_URL')

# DynamoDB table
table = dynamodb.Table(DYNAMODB_TABLE)


def update_job_status(job_id: str, status: str, **kwargs):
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
        
        table.update_item(
            Key={'job_id': job_id},
            UpdateExpression=update_expression,
            ExpressionAttributeNames=expression_names,
            ExpressionAttributeValues=expression_values
        )
        logger.info(f"Updated job {job_id} status to {status}")
    except Exception as e:
        logger.error(f"Failed to update job status: {e}")
        raise


def get_job_from_db(job_id: str) -> Optional[Dict[str, Any]]:
    """Get job details from DynamoDB"""
    try:
        response = table.get_item(Key={'job_id': job_id})
        return response.get('Item')
    except Exception as e:
        logger.error(f"Failed to get job from database: {e}")
        return None


def download_file_from_s3(s3_key: str, local_path: str):
    """Download file from S3"""
    try:
        s3.download_file(S3_BUCKET, s3_key, local_path)
        logger.info(f"Downloaded {s3_key} to {local_path}")
    except Exception as e:
        logger.error(f"Failed to download {s3_key}: {e}")
        raise


def upload_file_to_s3(local_path: str, s3_key: str):
    """Upload file to S3"""
    try:
        s3.upload_file(local_path, S3_BUCKET, s3_key)
        logger.info(f"Uploaded {local_path} to {s3_key}")
    except Exception as e:
        logger.error(f"Failed to upload to {s3_key}: {e}")
        raise


def process_with_whisper(audio_path: str, output_path: str, language: str = 'pt'):
    """Process audio with Whisper (simplified version for Lambda)"""
    try:
        import whisper
        
        # Load model (use smallest model for Lambda due to size constraints)
        model = whisper.load_model("tiny")
        
        # Transcribe
        result = model.transcribe(audio_path, language=language)
        
        # Create simple text output for Lambda
        transcript_text = result.get('text', '').strip()
        
        # Save as simple text file (no Word doc in Lambda due to size)
        with open(output_path, 'w', encoding='utf-8') as f:
            f.write(f"Transcrição - {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
            f.write("=" * 50 + "\n\n")
            f.write(transcript_text)
        
        logger.info("Whisper transcription completed")
        return True
    except Exception as e:
        logger.error(f"Whisper transcription failed: {e}")
        return False


def process_small_file(job_id: str) -> bool:
    """Process small audio/video file with Whisper"""
    logger.info(f"Processing small file for job {job_id}")
    
    try:
        # Get job details
        job = get_job_from_db(job_id)
        if not job:
            logger.error(f"Job {job_id} not found")
            return False
        
        # Update status to processing
        update_job_status(job_id, 'processing', progress=10.0)
        
        # Create temporary directory
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            
            # Download input file
            filename = job['filename']
            input_s3_key = f"inputs/{job_id}/{filename}"
            input_path = temp_path / filename
            
            download_file_from_s3(input_s3_key, str(input_path))
            update_job_status(job_id, 'processing', progress=30.0)
            
            # Convert to audio if needed (simplified - just copy for now)
            audio_path = input_path
            if input_path.suffix.lower() in ['.mp4', '.avi', '.mov', '.mkv']:
                # For Lambda, we'll skip video conversion due to ffmpeg complexity
                # In production, you might want to use a layer with ffmpeg
                logger.warning("Video conversion not supported in Lambda - processing as audio")
            
            update_job_status(job_id, 'processing', progress=50.0)
            
            # Process with Whisper
            output_path = temp_path / f"{input_path.stem}_transcription.txt"
            success = process_with_whisper(str(audio_path), str(output_path))
            
            if not success:
                raise Exception("Transcription processing failed")
            
            update_job_status(job_id, 'processing', progress=80.0)
            
            # Upload result
            output_s3_key = f"outputs/{job_id}/{output_path.name}"
            upload_file_to_s3(str(output_path), output_s3_key)
            
            # Update job as completed
            update_job_status(
                job_id, 
                'completed',
                progress=100.0,
                s3_output_key=output_s3_key
            )
            
            logger.info(f"Job {job_id} completed successfully")
            return True
            
    except Exception as e:
        logger.error(f"Job {job_id} failed: {e}", exc_info=True)
        update_job_status(job_id, 'failed', error_message=str(e))
        return False


def lambda_handler(event, context):
    """Lambda function handler"""
    try:
        logger.info(f"Lambda handler started with event: {json.dumps(event)}")
        
        # Extract job ID from SQS event
        job_id = None
        
        if 'Records' in event:
            # SQS trigger
            for record in event['Records']:
                if record.get('eventSource') == 'aws:sqs':
                    body = json.loads(record['body'])
                    job_id = body.get('job_id')
                    priority = body.get('priority', 0)
                    
                    # Only process high priority (small file) jobs in Lambda
                    if priority == 1:
                        break
                    else:
                        logger.info(f"Skipping low priority job {job_id} - should be processed by ECS")
                        return {'statusCode': 200, 'body': 'Skipped low priority job'}
        else:
            # Direct invocation
            job_id = event.get('job_id')
        
        if not job_id:
            logger.error("No job_id found in event")
            return {'statusCode': 400, 'body': 'Missing job_id'}
        
        # Process the job
        success = process_small_file(job_id)
        
        return {
            'statusCode': 200 if success else 500,
            'body': json.dumps({
                'job_id': job_id,
                'success': success,
                'processed_by': 'lambda'
            })
        }
        
    except Exception as e:
        logger.error(f"Lambda handler failed: {e}", exc_info=True)
        return {
            'statusCode': 500,
            'body': json.dumps({'error': str(e)})
        }