#!/bin/bash

# Deployment script for Transcription API
set -e

# Configuration
PROJECT_NAME="transcription-api"
AWS_REGION="${AWS_REGION:-us-east-1}"
ENVIRONMENT="${ENVIRONMENT:-dev}"
GEMINI_API_KEY="${GEMINI_API_KEY:-}"

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[0;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

# Functions
log() {
    echo -e "${BLUE}[$(date +'%Y-%m-%d %H:%M:%S')] $1${NC}"
}

success() {
    echo -e "${GREEN}[SUCCESS] $1${NC}"
}

warning() {
    echo -e "${YELLOW}[WARNING] $1${NC}"
}

error() {
    echo -e "${RED}[ERROR] $1${NC}"
    exit 1
}

check_dependencies() {
    log "Checking dependencies..."
    
    # Check AWS CLI
    if ! command -v aws &> /dev/null; then
        error "AWS CLI not found. Please install it: https://aws.amazon.com/cli/"
    fi
    
    # Check Terraform
    if ! command -v terraform &> /dev/null; then
        error "Terraform not found. Please install it: https://terraform.io/"
    fi
    
    # Check Docker
    if ! command -v docker &> /dev/null; then
        error "Docker not found. Please install it: https://docker.com/"
    fi
    
    # Check AWS credentials
    if ! aws sts get-caller-identity &> /dev/null; then
        error "AWS credentials not configured. Run 'aws configure' first."
    fi
    
    success "All dependencies found"
}

deploy_infrastructure() {
    log "Deploying infrastructure with Terraform..."
    
    cd infrastructure
    
    # Initialize Terraform
    terraform init
    
    # Plan deployment
    terraform plan \
        -var="environment=$ENVIRONMENT" \
        -var="aws_region=$AWS_REGION" \
        -out=tfplan
    
    # Apply deployment
    terraform apply tfplan
    
    # Get outputs
    BUCKET_NAME=$(terraform output -raw s3_bucket_name)
    DYNAMODB_TABLE=$(terraform output -raw dynamodb_table_name)
    ECR_REPOSITORY=$(terraform output -raw ecr_repository_url)
    ECS_CLUSTER=$(terraform output -raw ecs_cluster_name)
    
    # Export for other steps
    export TF_BUCKET_NAME="$BUCKET_NAME"
    export TF_DYNAMODB_TABLE="$DYNAMODB_TABLE"
    export TF_ECR_REPOSITORY="$ECR_REPOSITORY"
    export TF_ECS_CLUSTER="$ECS_CLUSTER"
    
    cd ..
    
    success "Infrastructure deployed successfully"
}

build_and_push_docker() {
    log "Building and pushing Docker image..."
    
    # Get AWS account ID
    AWS_ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
    
    # ECR repository URL
    ECR_REPO="$AWS_ACCOUNT_ID.dkr.ecr.$AWS_REGION.amazonaws.com/$PROJECT_NAME-$ENVIRONMENT-processor"
    
    # Login to ECR
    aws ecr get-login-password --region $AWS_REGION | docker login --username AWS --password-stdin $ECR_REPO
    
    # Build Docker image
    docker build -t $PROJECT_NAME-processor:latest -f worker/Dockerfile .
    
    # Tag for ECR
    docker tag $PROJECT_NAME-processor:latest $ECR_REPO:latest
    docker tag $PROJECT_NAME-processor:latest $ECR_REPO:$(git rev-parse --short HEAD)
    
    # Push to ECR
    docker push $ECR_REPO:latest
    docker push $ECR_REPO:$(git rev-parse --short HEAD)
    
    success "Docker image built and pushed successfully"
}

deploy_lambda() {
    log "Deploying Lambda function..."
    
    # Create deployment package
    cd worker
    zip -r lambda_processor.zip lambda_processor.py
    
    # Update Lambda function
    aws lambda update-function-code \
        --function-name "$PROJECT_NAME-$ENVIRONMENT-processor" \
        --zip-file fileb://lambda_processor.zip \
        --region $AWS_REGION
    
    # Update environment variables
    aws lambda update-function-configuration \
        --function-name "$PROJECT_NAME-$ENVIRONMENT-processor" \
        --environment "Variables={S3_BUCKET=$TF_BUCKET_NAME,DYNAMODB_TABLE=$TF_DYNAMODB_TABLE,AWS_REGION=$AWS_REGION}" \
        --region $AWS_REGION
    
    cd ..
    
    success "Lambda function deployed successfully"
}

update_ecs_service() {
    log "Updating ECS service..."
    
    # Update ECS service to use new image
    aws ecs update-service \
        --cluster "$TF_ECS_CLUSTER" \
        --service "$PROJECT_NAME-$ENVIRONMENT-processor-service" \
        --force-new-deployment \
        --region $AWS_REGION
    
    success "ECS service updated successfully"
}

setup_api_gateway() {
    log "Setting up API Gateway..."
    
    # This would typically be done through Terraform as well
    # For now, we'll just output the instructions
    
    warning "API Gateway setup not automated yet."
    warning "Please manually configure API Gateway to point to your Lambda functions or ECS service."
    warning "Alternatively, run the FastAPI application directly on ECS."
}

deploy_api() {
    log "Deploying API application..."
    
    # For now, we'll deploy as ECS service
    # In production, you might want to use API Gateway + Lambda or ELB + ECS
    
    warning "API deployment not fully automated yet."
    warning "To run the API:"
    warning "1. Build API Docker image"
    warning "2. Deploy as ECS service"
    warning "3. Configure load balancer"
    warning "4. Set up domain and SSL"
}

validate_deployment() {
    log "Validating deployment..."
    
    # Check if infrastructure exists
    if aws s3api head-bucket --bucket "$TF_BUCKET_NAME" 2>/dev/null; then
        success "S3 bucket is accessible"
    else
        error "S3 bucket not accessible"
    fi
    
    if aws dynamodb describe-table --table-name "$TF_DYNAMODB_TABLE" --region $AWS_REGION &>/dev/null; then
        success "DynamoDB table exists"
    else
        error "DynamoDB table not found"
    fi
    
    # Check Lambda function
    if aws lambda get-function --function-name "$PROJECT_NAME-$ENVIRONMENT-processor" --region $AWS_REGION &>/dev/null; then
        success "Lambda function deployed"
    else
        warning "Lambda function not found or not accessible"
    fi
    
    success "Deployment validation completed"
}

cleanup() {
    log "Cleaning up temporary files..."
    rm -f worker/lambda_processor.zip
    rm -f infrastructure/tfplan
    success "Cleanup completed"
}

show_usage() {
    echo "Usage: $0 [COMMAND]"
    echo ""
    echo "Commands:"
    echo "  full        Full deployment (default)"
    echo "  infra       Deploy infrastructure only"
    echo "  docker      Build and push Docker image only"
    echo "  lambda      Deploy Lambda function only"
    echo "  validate    Validate deployment"
    echo "  destroy     Destroy all infrastructure"
    echo "  help        Show this help"
    echo ""
    echo "Environment variables:"
    echo "  AWS_REGION      AWS region (default: us-east-1)"
    echo "  ENVIRONMENT     Environment name (default: dev)"
    echo "  GEMINI_API_KEY  Gemini API key for testing"
}

destroy_infrastructure() {
    log "Destroying infrastructure..."
    
    warning "This will destroy all infrastructure including data!"
    read -p "Are you sure? (yes/no): " confirm
    
    if [ "$confirm" = "yes" ]; then
        cd infrastructure
        terraform destroy \
            -var="environment=$ENVIRONMENT" \
            -var="aws_region=$AWS_REGION" \
            -auto-approve
        cd ..
        success "Infrastructure destroyed"
    else
        log "Destruction cancelled"
    fi
}

main() {
    local command="${1:-full}"
    
    case $command in
        "full")
            log "Starting full deployment..."
            check_dependencies
            deploy_infrastructure
            build_and_push_docker
            deploy_lambda
            update_ecs_service
            validate_deployment
            cleanup
            success "Full deployment completed!"
            ;;
        "infra")
            check_dependencies
            deploy_infrastructure
            ;;
        "docker")
            check_dependencies
            build_and_push_docker
            ;;
        "lambda")
            check_dependencies
            deploy_lambda
            ;;
        "validate")
            validate_deployment
            ;;
        "destroy")
            destroy_infrastructure
            ;;
        "help"|"-h"|"--help")
            show_usage
            ;;
        *)
            error "Unknown command: $command. Use 'help' for usage."
            ;;
    esac
}

# Trap to cleanup on exit
trap cleanup EXIT

# Run main function with all arguments
main "$@"