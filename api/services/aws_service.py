import boto3
import json
from datetime import datetime, timedelta
from typing import Optional, Dict, Any, List
from botocore.exceptions import ClientError
import logging

from ..config import settings, get_s3_input_key, get_s3_output_key, get_ecs_task_name
from ..models import JobRecord, JobStatus

logger = logging.getLogger(__name__)


class AWSService:
    def __init__(self):
        self.s3 = boto3.client('s3', region_name=settings.aws_region)
        self.dynamodb = boto3.resource('dynamodb', region_name=settings.aws_region)
        self.sqs = boto3.client('sqs', region_name=settings.aws_region)
        self.ecs = boto3.client('ecs', region_name=settings.aws_region)
        
        self.table = self.dynamodb.Table(settings.dynamodb_table)
        self.queue_url = self._get_queue_url()
    
    def _get_queue_url(self) -> str:
        """Get SQS queue URL"""
        try:
            response = self.sqs.get_queue_url(QueueName=settings.sqs_queue_name)
            return response['QueueUrl']
        except ClientError as e:
            logger.error(f"Failed to get queue URL: {e}")
            raise
    
    # S3 Operations
    def generate_presigned_upload_url(self, job_id: str, filename: str, content_type: str) -> str:
        """Generate presigned URL for file upload"""
        key = get_s3_input_key(job_id, filename)
        
        try:
            url = self.s3.generate_presigned_url(
                'put_object',
                Params={
                    'Bucket': settings.s3_bucket,
                    'Key': key,
                    'ContentType': content_type
                },
                ExpiresIn=settings.upload_url_expires_minutes * 60
            )
            return url
        except ClientError as e:
            logger.error(f"Failed to generate presigned upload URL: {e}")
            raise
    
    def generate_presigned_download_url(self, job_id: str, filename: str) -> Optional[str]:
        """Generate presigned URL for file download"""
        key = get_s3_output_key(job_id, filename)
        
        try:
            # Check if file exists
            self.s3.head_object(Bucket=settings.s3_bucket, Key=key)
            
            url = self.s3.generate_presigned_url(
                'get_object',
                Params={
                    'Bucket': settings.s3_bucket,
                    'Key': key
                },
                ExpiresIn=settings.download_url_expires_minutes * 60
            )
            return url
        except ClientError as e:
            if e.response['Error']['Code'] == '404':
                return None
            logger.error(f"Failed to generate presigned download URL: {e}")
            raise
    
    def get_file_info(self, job_id: str, filename: str) -> Optional[Dict[str, Any]]:
        """Get file metadata from S3"""
        key = get_s3_input_key(job_id, filename)
        
        try:
            response = self.s3.head_object(Bucket=settings.s3_bucket, Key=key)
            return {
                'size_bytes': response['ContentLength'],
                'last_modified': response['LastModified'],
                'content_type': response.get('ContentType', 'application/octet-stream')
            }
        except ClientError as e:
            if e.response['Error']['Code'] == '404':
                return None
            logger.error(f"Failed to get file info: {e}")
            raise
    
    def delete_job_files(self, job_id: str):
        """Delete all files associated with a job"""
        try:
            # List all objects with job_id prefix
            paginator = self.s3.get_paginator('list_objects_v2')
            pages = paginator.paginate(
                Bucket=settings.s3_bucket,
                Prefix=f"inputs/{job_id}/"
            )
            
            objects_to_delete = []
            for page in pages:
                if 'Contents' in page:
                    objects_to_delete.extend([{'Key': obj['Key']} for obj in page['Contents']])
            
            # Also check outputs and segments
            for prefix in [f"outputs/{job_id}/", f"segments/{job_id}/"]:
                pages = paginator.paginate(Bucket=settings.s3_bucket, Prefix=prefix)
                for page in pages:
                    if 'Contents' in page:
                        objects_to_delete.extend([{'Key': obj['Key']} for obj in page['Contents']])
            
            # Delete objects in batches
            if objects_to_delete:
                for i in range(0, len(objects_to_delete), 1000):
                    batch = objects_to_delete[i:i+1000]
                    self.s3.delete_objects(
                        Bucket=settings.s3_bucket,
                        Delete={'Objects': batch}
                    )
            
            logger.info(f"Deleted {len(objects_to_delete)} files for job {job_id}")
        except ClientError as e:
            logger.error(f"Failed to delete job files: {e}")
            raise
    
    # DynamoDB Operations
    def create_job(self, job: JobRecord) -> JobRecord:
        """Create new job record"""
        try:
            item = job.dict()
            item['created_at'] = item['created_at'].isoformat()
            if item.get('started_at'):
                item['started_at'] = item['started_at'].isoformat()
            if item.get('completed_at'):
                item['completed_at'] = item['completed_at'].isoformat()
            
            self.table.put_item(Item=item)
            return job
        except ClientError as e:
            logger.error(f"Failed to create job: {e}")
            raise
    
    def get_job(self, job_id: str) -> Optional[JobRecord]:
        """Get job by ID"""
        try:
            response = self.table.get_item(Key={'job_id': job_id})
            if 'Item' not in response:
                return None
            
            item = response['Item']
            # Convert ISO strings back to datetime
            if item.get('created_at'):
                item['created_at'] = datetime.fromisoformat(item['created_at'])
            if item.get('started_at'):
                item['started_at'] = datetime.fromisoformat(item['started_at'])
            if item.get('completed_at'):
                item['completed_at'] = datetime.fromisoformat(item['completed_at'])
            
            return JobRecord(**item)
        except ClientError as e:
            logger.error(f"Failed to get job: {e}")
            raise
    
    def update_job_status(self, job_id: str, status: JobStatus, **kwargs) -> bool:
        """Update job status and other fields"""
        try:
            update_expression = "SET #status = :status"
            expression_values = {':status': status.value}
            expression_names = {'#status': 'status'}
            
            # Add timestamp based on status
            now = datetime.utcnow().isoformat()
            if status == JobStatus.PROCESSING and 'started_at' not in kwargs:
                kwargs['started_at'] = now
            elif status in [JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELLED]:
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
            return True
        except ClientError as e:
            logger.error(f"Failed to update job status: {e}")
            raise
    
    def list_jobs(self, limit: int = 50, last_key: Optional[str] = None) -> Dict[str, Any]:
        """List jobs with pagination"""
        try:
            scan_kwargs = {
                'Limit': limit,
                'ScanIndexForward': False  # Most recent first
            }
            
            if last_key:
                scan_kwargs['ExclusiveStartKey'] = {'job_id': last_key}
            
            response = self.table.scan(**scan_kwargs)
            
            jobs = []
            for item in response.get('Items', []):
                # Convert ISO strings back to datetime
                if item.get('created_at'):
                    item['created_at'] = datetime.fromisoformat(item['created_at'])
                if item.get('started_at'):
                    item['started_at'] = datetime.fromisoformat(item['started_at'])
                if item.get('completed_at'):
                    item['completed_at'] = datetime.fromisoformat(item['completed_at'])
                jobs.append(JobRecord(**item))
            
            return {
                'jobs': jobs,
                'last_key': response.get('LastEvaluatedKey', {}).get('job_id')
            }
        except ClientError as e:
            logger.error(f"Failed to list jobs: {e}")
            raise
    
    def delete_job(self, job_id: str) -> bool:
        """Delete job record"""
        try:
            self.table.delete_item(Key={'job_id': job_id})
            return True
        except ClientError as e:
            logger.error(f"Failed to delete job: {e}")
            raise
    
    # SQS Operations
    def enqueue_job(self, job_id: str, priority: int = 0) -> bool:
        """Add job to processing queue"""
        try:
            message = {
                'job_id': job_id,
                'timestamp': datetime.utcnow().isoformat(),
                'priority': priority
            }
            
            self.sqs.send_message(
                QueueUrl=self.queue_url,
                MessageBody=json.dumps(message),
                MessageGroupId='transcription',  # For FIFO queue
                MessageDeduplicationId=job_id
            )
            return True
        except ClientError as e:
            logger.error(f"Failed to enqueue job: {e}")
            raise
    
    def dequeue_job(self, visibility_timeout: int = 600) -> Optional[Dict[str, Any]]:
        """Get next job from queue"""
        try:
            response = self.sqs.receive_message(
                QueueUrl=self.queue_url,
                MaxNumberOfMessages=1,
                VisibilityTimeoutSeconds=visibility_timeout,
                WaitTimeSeconds=20  # Long polling
            )
            
            messages = response.get('Messages', [])
            if not messages:
                return None
            
            message = messages[0]
            body = json.loads(message['Body'])
            
            return {
                'job_id': body['job_id'],
                'receipt_handle': message['ReceiptHandle'],
                'timestamp': body['timestamp'],
                'priority': body.get('priority', 0)
            }
        except ClientError as e:
            logger.error(f"Failed to dequeue job: {e}")
            raise
    
    def delete_message(self, receipt_handle: str) -> bool:
        """Delete message from queue after processing"""
        try:
            self.sqs.delete_message(
                QueueUrl=self.queue_url,
                ReceiptHandle=receipt_handle
            )
            return True
        except ClientError as e:
            logger.error(f"Failed to delete message: {e}")
            raise
    
    # ECS Operations
    def start_transcription_task(self, job_id: str, environment: Dict[str, str]) -> str:
        """Start ECS Fargate task for transcription"""
        try:
            task_name = get_ecs_task_name(job_id)
            
            # Override environment variables
            env_overrides = []
            for key, value in environment.items():
                env_overrides.append({
                    'name': key,
                    'value': str(value)
                })
            
            response = self.ecs.run_task(
                cluster=settings.ecs_cluster_name,
                taskDefinition=settings.ecs_task_definition,
                launchType='FARGATE',
                capacityProviderStrategy=[
                    {
                        'capacityProvider': 'FARGATE_SPOT',
                        'weight': 1,
                        'base': 0
                    }
                ],
                overrides={
                    'containerOverrides': [
                        {
                            'name': 'transcription-processor',
                            'environment': env_overrides
                        }
                    ]
                },
                tags=[
                    {'key': 'JobId', 'value': job_id},
                    {'key': 'Service', 'value': 'transcription-api'}
                ]
            )
            
            task_arn = response['tasks'][0]['taskArn']
            logger.info(f"Started ECS task {task_arn} for job {job_id}")
            return task_arn
        except ClientError as e:
            logger.error(f"Failed to start ECS task: {e}")
            raise
    
    def stop_transcription_task(self, job_id: str) -> bool:
        """Stop ECS task for job"""
        try:
            # List tasks with job tag
            response = self.ecs.list_tasks(
                cluster=settings.ecs_cluster_name,
                desiredStatus='RUNNING'
            )
            
            for task_arn in response.get('taskArns', []):
                # Get task details to check tags
                task_details = self.ecs.describe_tasks(
                    cluster=settings.ecs_cluster_name,
                    tasks=[task_arn]
                )
                
                for task in task_details['tasks']:
                    tags = {tag['key']: tag['value'] for tag in task.get('tags', [])}
                    if tags.get('JobId') == job_id:
                        self.ecs.stop_task(
                            cluster=settings.ecs_cluster_name,
                            task=task_arn,
                            reason=f"Job {job_id} cancelled"
                        )
                        logger.info(f"Stopped ECS task {task_arn} for job {job_id}")
                        return True
            
            return False
        except ClientError as e:
            logger.error(f"Failed to stop ECS task: {e}")
            raise