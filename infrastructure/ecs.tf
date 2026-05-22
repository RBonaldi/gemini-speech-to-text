# ECS Task Definition for Transcription Processor
resource "aws_ecs_task_definition" "transcription_processor" {
  family                   = "${local.name_prefix}-processor"
  network_mode             = "awsvpc"
  requires_compatibilities = ["FARGATE"]
  cpu                      = "2048"   # 2 vCPU
  memory                   = "4096"   # 4 GB RAM
  execution_role_arn       = aws_iam_role.ecs_task_execution.arn
  task_role_arn           = aws_iam_role.ecs_task.arn

  container_definitions = jsonencode([
    {
      name  = "transcription-processor"
      image = "${aws_ecr_repository.transcription_processor.repository_url}:latest"
      
      essential = true
      
      # Resource limits
      memory = 4096
      cpu    = 2048
      
      # Environment variables (will be overridden at runtime)
      environment = [
        {
          name  = "AWS_REGION"
          value = var.aws_region
        },
        {
          name  = "S3_BUCKET"
          value = aws_s3_bucket.transcription_storage.bucket
        },
        {
          name  = "DYNAMODB_TABLE"
          value = aws_dynamodb_table.transcription_jobs.name
        },
        {
          name  = "SQS_QUEUE_URL"
          value = aws_sqs_queue.transcription_queue.url
        }
      ]
      
      # Logging
      logConfiguration = {
        logDriver = "awslogs"
        options = {
          awslogs-group         = aws_cloudwatch_log_group.ecs_logs.name
          awslogs-region        = var.aws_region
          awslogs-stream-prefix = "ecs"
        }
      }
      
      # Health check
      healthCheck = {
        command = ["CMD-SHELL", "python -c 'import sys; sys.exit(0)'"]
        interval = 30
        timeout = 5
        retries = 3
        startPeriod = 60
      }
    }
  ])

  tags = {
    Name = "${local.name_prefix}-processor-task"
  }
}

# CloudWatch Log Group for ECS
resource "aws_cloudwatch_log_group" "ecs_logs" {
  name              = "/ecs/${local.name_prefix}-processor"
  retention_in_days = 7

  tags = {
    Name = "${local.name_prefix}-ecs-logs"
  }
}

# Auto Scaling for ECS Service (if running as service)
resource "aws_appautoscaling_target" "ecs_target" {
  max_capacity       = var.max_concurrent_jobs
  min_capacity       = 0
  resource_id        = "service/${aws_ecs_cluster.transcription.name}/${aws_ecs_service.transcription_processor.name}"
  scalable_dimension = "ecs:service:DesiredCount"
  service_namespace  = "ecs"
}

resource "aws_appautoscaling_policy" "ecs_policy_up" {
  name               = "${local.name_prefix}-scale-up"
  policy_type        = "TargetTrackingScaling"
  resource_id        = aws_appautoscaling_target.ecs_target.resource_id
  scalable_dimension = aws_appautoscaling_target.ecs_target.scalable_dimension
  service_namespace  = aws_appautoscaling_target.ecs_target.service_namespace

  target_tracking_scaling_policy_configuration {
    predefined_metric_specification {
      predefined_metric_type = "AWSSQSQueueApproximateNumberOfVisibleMessages"
      resource_label         = aws_sqs_queue.transcription_queue.name
    }
    
    target_value       = 2.0  # Scale up when more than 2 messages in queue
    scale_out_cooldown = 300
    scale_in_cooldown  = 300
  }
}

# ECS Service (for continuous processing)
resource "aws_ecs_service" "transcription_processor" {
  name            = "${local.name_prefix}-processor-service"
  cluster         = aws_ecs_cluster.transcription.id
  task_definition = aws_ecs_task_definition.transcription_processor.arn
  desired_count   = 0  # Start with 0, scale based on queue

  capacity_provider_strategy {
    capacity_provider = "FARGATE_SPOT"
    weight            = 100
    base              = 0
  }

  network_configuration {
    subnets          = aws_subnet.private[*].id
    security_groups  = [aws_security_group.ecs_tasks.id]
    assign_public_ip = false
  }

  deployment_configuration {
    maximum_percent         = 200
    minimum_healthy_percent = 0
  }

  tags = {
    Name = "${local.name_prefix}-processor-service"
  }
}

# Lambda Function for small file processing
data "archive_file" "lambda_processor" {
  type        = "zip"
  output_path = "/tmp/lambda_processor.zip"
  
  source {
    content = templatefile("${path.module}/../worker/lambda_processor.py", {
      s3_bucket = aws_s3_bucket.transcription_storage.bucket
      dynamodb_table = aws_dynamodb_table.transcription_jobs.name
    })
    filename = "lambda_function.py"
  }
}

resource "aws_lambda_function" "transcription_processor" {
  filename         = data.archive_file.lambda_processor.output_path
  function_name    = "${local.name_prefix}-processor"
  role            = aws_iam_role.lambda_execution.arn
  handler         = "lambda_function.lambda_handler"
  runtime         = "python3.11"
  timeout         = 900  # 15 minutes
  memory_size     = 3008  # Maximum memory for better performance

  source_code_hash = data.archive_file.lambda_processor.output_base64sha256

  environment {
    variables = {
      S3_BUCKET      = aws_s3_bucket.transcription_storage.bucket
      DYNAMODB_TABLE = aws_dynamodb_table.transcription_jobs.name
      SQS_QUEUE_URL  = aws_sqs_queue.transcription_queue.url
      AWS_REGION     = var.aws_region
    }
  }

  # VPC configuration for accessing private resources
  vpc_config {
    subnet_ids         = aws_subnet.private[*].id
    security_group_ids = [aws_security_group.ecs_tasks.id]
  }

  tags = {
    Name = "${local.name_prefix}-processor-lambda"
  }
}

# SQS trigger for Lambda
resource "aws_lambda_event_source_mapping" "sqs_trigger" {
  event_source_arn = aws_sqs_queue.transcription_queue.arn
  function_name    = aws_lambda_function.transcription_processor.arn
  batch_size       = 1
  
  # Filter for small files only
  filter_criteria {
    filter {
      pattern = jsonencode({
        "priority": [1]  # High priority = small files
      })
    }
  }
}

# CloudWatch alarms for monitoring
resource "aws_cloudwatch_metric_alarm" "queue_depth" {
  alarm_name          = "${local.name_prefix}-queue-depth"
  comparison_operator = "GreaterThanThreshold"
  evaluation_periods  = "2"
  metric_name         = "ApproximateNumberOfVisibleMessages"
  namespace           = "AWS/SQS"
  period              = "300"
  statistic           = "Average"
  threshold           = "10"
  alarm_description   = "This metric monitors SQS queue depth"
  alarm_actions       = [aws_sns_topic.alerts.arn]

  dimensions = {
    QueueName = aws_sqs_queue.transcription_queue.name
  }

  tags = {
    Name = "${local.name_prefix}-queue-depth-alarm"
  }
}

resource "aws_cloudwatch_metric_alarm" "ecs_cpu_high" {
  alarm_name          = "${local.name_prefix}-ecs-cpu-high"
  comparison_operator = "GreaterThanThreshold"
  evaluation_periods  = "2"
  metric_name         = "CPUUtilization"
  namespace           = "AWS/ECS"
  period              = "300"
  statistic           = "Average"
  threshold           = "80"
  alarm_description   = "This metric monitors ECS CPU utilization"
  alarm_actions       = [aws_sns_topic.alerts.arn]

  dimensions = {
    ServiceName = aws_ecs_service.transcription_processor.name
    ClusterName = aws_ecs_cluster.transcription.name
  }

  tags = {
    Name = "${local.name_prefix}-ecs-cpu-alarm"
  }
}

# SNS topic for alerts
resource "aws_sns_topic" "alerts" {
  name = "${local.name_prefix}-alerts"

  tags = {
    Name = "${local.name_prefix}-alerts"
  }
}

# Additional variables for ECS configuration
variable "max_concurrent_jobs" {
  description = "Maximum number of concurrent processing jobs"
  type        = number
  default     = 5
}