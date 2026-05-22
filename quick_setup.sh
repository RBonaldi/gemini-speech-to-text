#!/bin/bash

# Quick setup script for local development with minimal AWS resources
set -e

# Configuration
PROJECT_NAME="transcription-api-dev"
AWS_REGION="${AWS_REGION:-us-east-1}"
BUCKET_NAME="${PROJECT_NAME}-storage-$(date +%s)"

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[0;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

log() {
    echo -e "${BLUE}[$(date +'%H:%M:%S')] $1${NC}"
}

success() {
    echo -e "${GREEN}[SUCCESS] $1${NC}"
}

error() {
    echo -e "${RED}[ERROR] $1${NC}"
    exit 1
}

log "Setting up minimal AWS resources for local development..."

# Create S3 bucket
log "Creating S3 bucket: $BUCKET_NAME"
if aws s3 mb s3://$BUCKET_NAME --region $AWS_REGION 2>/dev/null; then
    success "S3 bucket created"
else
    error "Failed to create S3 bucket"
fi

# Enable versioning
aws s3api put-bucket-versioning \
    --bucket $BUCKET_NAME \
    --versioning-configuration Status=Enabled

# Create DynamoDB table
TABLE_NAME="${PROJECT_NAME}-jobs"
log "Creating DynamoDB table: $TABLE_NAME"

if aws dynamodb create-table \
    --table-name $TABLE_NAME \
    --attribute-definitions \
        AttributeName=job_id,AttributeType=S \
    --key-schema \
        AttributeName=job_id,KeyType=HASH \
    --billing-mode PAY_PER_REQUEST \
    --region $AWS_REGION > /dev/null 2>&1; then
    success "DynamoDB table created"
else
    log "DynamoDB table might already exist, continuing..."
fi

# Wait for table to be active
log "Waiting for DynamoDB table to be active..."
aws dynamodb wait table-exists --table-name $TABLE_NAME --region $AWS_REGION

# Create .env file for local development
log "Creating .env file for local API..."
cat > api/.env << EOF
# Local development configuration
AWS_REGION=$AWS_REGION
S3_BUCKET=$BUCKET_NAME
DYNAMODB_TABLE=$TABLE_NAME
ENVIRONMENT=development
GEMINI_API_KEY=AIzaSyDrVhXmlIIk9banWRcY7FHNx6qxmmmS9MU
MAX_FILE_SIZE_MB=100
UPLOAD_URL_EXPIRES_MINUTES=60
DOWNLOAD_URL_EXPIRES_MINUTES=1440
CORS_ORIGINS=["*"]
LOG_LEVEL=DEBUG
ENABLE_DEBUG=true
EOF

# Install Python dependencies
log "Installing Python dependencies..."
if [ ! -f "api/requirements.txt" ]; then
    cat > api/requirements.txt << EOF
fastapi==0.104.1
uvicorn==0.24.0
boto3==1.34.0
pydantic==2.5.0
pydantic-settings==2.1.0
python-multipart==0.0.6
httpx==0.25.2
python-dotenv==1.0.0
EOF
fi

pip install -r api/requirements.txt > /dev/null 2>&1 || pip3 install -r api/requirements.txt > /dev/null 2>&1

success "Setup completed!"
echo
echo "📋 Resources created:"
echo "   • S3 Bucket: $BUCKET_NAME"
echo "   • DynamoDB Table: $TABLE_NAME"
echo
echo "🚀 To start the API:"
echo "   cd api && python -m uvicorn main:app --reload --port 8000"
echo
echo "🧪 API will be available at: http://localhost:8000"
echo "📖 API docs: http://localhost:8000/docs"
echo
echo "🧹 To cleanup later:"
echo "   aws s3 rb s3://$BUCKET_NAME --force"
echo "   aws dynamodb delete-table --table-name $TABLE_NAME --region $AWS_REGION"