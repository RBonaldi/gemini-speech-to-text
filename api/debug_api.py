#!/usr/bin/env python3
"""
Debug version of the API
"""
import logging
import os
import uuid
import boto3
from datetime import datetime, timedelta
from typing import Optional
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Form
from pydantic import BaseModel
import uvicorn

# Load environment variables
load_dotenv()

# Configuration
AWS_REGION = os.getenv('AWS_REGION', 'us-east-1')
S3_BUCKET = os.getenv('S3_BUCKET')
DYNAMODB_TABLE = os.getenv('DYNAMODB_TABLE')

print(f"AWS_REGION: {AWS_REGION}")
print(f"S3_BUCKET: {S3_BUCKET}")
print(f"DYNAMODB_TABLE: {DYNAMODB_TABLE}")

if not all([S3_BUCKET, DYNAMODB_TABLE]):
    raise ValueError(f"Missing env vars: S3_BUCKET={S3_BUCKET}, DYNAMODB_TABLE={DYNAMODB_TABLE}")

# Test AWS connection
try:
    s3 = boto3.client('s3', region_name=AWS_REGION)
    dynamodb = boto3.resource('dynamodb', region_name=AWS_REGION)
    table = dynamodb.Table(DYNAMODB_TABLE)
    print("✅ AWS connection successful")
except Exception as e:
    print(f"❌ AWS connection failed: {e}")
    raise

# Configure logging
logging.basicConfig(level=logging.DEBUG)
logger = logging.getLogger(__name__)

app = FastAPI(title="Debug Transcription API")

class UploadResponse(BaseModel):
    job_id: str
    upload_url: str
    expires_at: datetime

@app.get("/")
async def root():
    return {"message": "Debug API", "s3_bucket": S3_BUCKET, "dynamodb_table": DYNAMODB_TABLE}

@app.get("/health")
async def health():
    return {"status": "healthy"}

@app.post("/upload", response_model=UploadResponse)
async def upload(filename: str = Form(...), content_type: str = Form(...)):
    """Simple upload endpoint"""
    try:
        logger.info(f"Creating upload for {filename} ({content_type})")
        
        job_id = str(uuid.uuid4())
        s3_key = f"inputs/{job_id}/{filename}"
        
        # Generate presigned URL
        upload_url = s3.generate_presigned_url(
            'put_object',
            Params={
                'Bucket': S3_BUCKET,
                'Key': s3_key,
                'ContentType': content_type
            },
            ExpiresIn=3600
        )
        
        # Save to DynamoDB
        item = {
            'job_id': job_id,
            'filename': filename,
            'status': 'pending',
            'created_at': datetime.utcnow().isoformat(),
            's3_key': s3_key
        }
        table.put_item(Item=item)
        
        logger.info(f"✅ Job created: {job_id}")
        
        return UploadResponse(
            job_id=job_id,
            upload_url=upload_url,
            expires_at=datetime.utcnow() + timedelta(hours=1)
        )
        
    except Exception as e:
        logger.error(f"❌ Upload failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Upload failed: {str(e)}")

@app.get("/job/{job_id}")
async def get_job(job_id: str):
    """Get job status"""
    try:
        response = table.get_item(Key={'job_id': job_id})
        if 'Item' not in response:
            raise HTTPException(status_code=404, detail="Job not found")
        return response['Item']
    except Exception as e:
        logger.error(f"Get job failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))

if __name__ == "__main__":
    uvicorn.run("debug_api:app", host="0.0.0.0", port=8002, reload=True)