# Transcription API

Uma API escalável para transcrição de áudio e vídeo usando AWS, Gemini e Whisper.

## Arquitetura

### Visão Geral
- **API Gateway + Lambda**: Endpoints para upload e gerenciamento
- **S3**: Armazenamento de arquivos e resultados
- **DynamoDB**: Tracking de jobs e metadados
- **SQS**: Fila para processamento assíncrono
- **ECS Fargate Spot**: Processamento de arquivos grandes
- **Lambda**: Processamento de arquivos pequenos

### Fluxo de Processamento
1. **Upload**: Cliente recebe URL pré-assinada via API
2. **Process**: API adiciona job à fila SQS
3. **Processing**: Lambda (pequenos) ou ECS (grandes) processa
4. **Complete**: Resultado salvo no S3, status atualizado

## Deployment

### Pré-requisitos
- AWS CLI configurado
- Terraform >= 1.0
- Docker
- Git

### Deploy Completo
```bash
# Configurar variáveis
export AWS_REGION=us-east-1
export ENVIRONMENT=dev
export GEMINI_API_KEY=sua_chave_aqui

# Deploy completo
./deploy.sh full
```

### Deploy por Etapas
```bash
# Apenas infraestrutura
./deploy.sh infra

# Apenas Docker
./deploy.sh docker

# Apenas Lambda
./deploy.sh lambda

# Validar deployment
./deploy.sh validate
```

## Uso da API

### 1. Criar Job de Upload
```bash
curl -X POST "https://api.example.com/api/v1/jobs/upload" \
  -H "Content-Type: application/json" \
  -d '{
    "filename": "video.mp4",
    "content_type": "video/mp4",
    "provider": "gemini",
    "webhook_url": "https://your-app.com/webhook"
  }'
```

**Response:**
```json
{
  "job_id": "uuid-aqui",
  "upload_url": "https://s3-presigned-url",
  "expires_at": "2024-01-01T10:00:00Z",
  "max_size_mb": 1024
}
```

### 2. Upload do Arquivo
```bash
curl -X PUT "https://s3-presigned-url" \
  -H "Content-Type: video/mp4" \
  --data-binary @video.mp4
```

### 3. Iniciar Processamento
```bash
curl -X POST "https://api.example.com/api/v1/jobs/process" \
  -H "Content-Type: application/json" \
  -d '{
    "job_id": "uuid-aqui",
    "gemini_api_key": "sua-chave",
    "segment_duration_minutes": 15
  }'
```

### 4. Consultar Status
```bash
curl "https://api.example.com/api/v1/jobs/uuid-aqui"
```

**Response:**
```json
{
  "job_id": "uuid-aqui",
  "status": "processing",
  "filename": "video.mp4",
  "provider": "gemini",
  "progress": 45.0,
  "created_at": "2024-01-01T09:00:00Z",
  "estimated_completion": "2024-01-01T10:30:00Z"
}
```

### 5. Download do Resultado
```bash
curl "https://api.example.com/api/v1/jobs/uuid-aqui/download"
```

**Response:**
```json
{
  "download_url": "https://s3-presigned-download-url",
  "expires_in_minutes": 1440
}
```

## Configuração

### Variáveis de Ambiente

#### Infraestrutura
- `AWS_REGION`: Região AWS (default: us-east-1)
- `ENVIRONMENT`: Ambiente (dev/staging/prod)
- `S3_BUCKET`: Nome do bucket S3
- `DYNAMODB_TABLE`: Nome da tabela DynamoDB

#### API
- `MAX_FILE_SIZE_MB`: Tamanho máximo do arquivo (default: 1024)
- `UPLOAD_URL_EXPIRES_MINUTES`: Expiração do upload (default: 60)
- `DOWNLOAD_URL_EXPIRES_MINUTES`: Expiração do download (default: 1440)

#### Processamento
- `MAX_CONCURRENT_JOBS`: Jobs simultâneos (default: 5)
- `SEGMENT_DURATION_MINUTES`: Duração dos segmentos (default: 15)

### Custos Estimados

#### Por vídeo de 3h:
- **S3 Storage**: ~$0.01
- **ECS Fargate Spot**: ~$0.05
- **Gemini API**: ~$0.50
- **DynamoDB**: ~$0.001
- **Lambda/SQS**: ~$0.001
- **Total**: ~$0.56

#### Economia vs Normal:
- **Fargate Spot**: 70% desconto vs On-Demand
- **Segmentos 15min**: 50% menos tokens que 30min
- **S3 Intelligent Tiering**: Automático para IA após 30 dias

## Monitoramento

### CloudWatch Métricas
- Queue depth (SQS)
- ECS CPU/Memory utilization
- Lambda duration/errors
- S3 request metrics
- DynamoDB throttling

### Alarms
- Queue muito cheia (>10 mensagens)
- ECS CPU alto (>80%)
- Lambda timeouts
- DynamoDB throttling

### Logs
- ECS: `/ecs/transcription-api-{env}-processor`
- Lambda: `/aws/lambda/transcription-api-{env}-processor`
- API Gateway: CloudWatch Logs

## Desenvolvimento Local

### API Local
```bash
# Instalar dependências
pip install -r api/requirements.txt

# Configurar variáveis
export AWS_REGION=us-east-1
export S3_BUCKET=transcription-api-dev-storage-xxx
export DYNAMODB_TABLE=transcription-api-dev-jobs

# Rodar API
cd api
uvicorn main:app --reload --host 0.0.0.0 --port 8000
```

### Worker Local
```bash
# Processar job específico
cd worker
JOB_ID=uuid-aqui python processor.py

# Rodar worker contínuo
SQS_QUEUE_URL=https://sqs.us-east-1.amazonaws.com/xxx/queue python processor.py
```

### Docker Local
```bash
# Build
docker build -t transcription-processor -f worker/Dockerfile .

# Run
docker run -e JOB_ID=uuid-aqui \
  -e AWS_REGION=us-east-1 \
  -e S3_BUCKET=bucket-name \
  -e DYNAMODB_TABLE=table-name \
  transcription-processor
```

## Troubleshooting

### Common Issues

#### "Job not found"
- Verificar se o job_id está correto
- Confirmar região AWS
- Checar permissões DynamoDB

#### "File not uploaded"
- Verificar se upload foi feito com sucesso
- Confirmar content-type correto
- Checar expiração da URL

#### "Processing timeout"
- Aumentar timeout do ECS task
- Verificar recursos (CPU/Memory)
- Checar logs para erros específicos

#### "Gemini quota exceeded"
- Verificar chave API válida
- Confirmar quota disponível
- Tentar com modelo diferente

### Logs Úteis
```bash
# ECS logs
aws logs tail /ecs/transcription-api-dev-processor --follow

# Lambda logs
aws logs tail /aws/lambda/transcription-api-dev-processor --follow

# DynamoDB items
aws dynamodb scan --table-name transcription-api-dev-jobs
```

## Segurança

### IAM Permissions
- Princípio do menor privilégio
- Roles específicas para cada serviço
- Sem credenciais hardcoded

### Network Security
- VPC privada para ECS
- Security Groups restritivos
- NAT Gateway para saída

### Data Security
- Encryption at rest (S3, DynamoDB)
- Encryption in transit (HTTPS/TLS)
- Presigned URLs com expiração

## Manutenção

### Cleanup Automático
```bash
# Limpar jobs antigos (>30 dias)
curl -X POST "https://api.example.com/api/v1/admin/cleanup?days=30"
```

### Backup
- DynamoDB Point-in-time Recovery habilitado
- S3 Versioning habilitado
- Lifecycle policies configuradas

### Updates
```bash
# Deploy nova versão
git pull origin main
./deploy.sh full

# Rollback se necessário
terraform apply -target=aws_ecs_task_definition.transcription_processor
```

## Scaling

### Auto-scaling
- ECS service scale baseado na fila SQS
- Lambda concurrency automática
- DynamoDB on-demand pricing

### Performance Tuning
- ECS: Ajustar CPU/Memory baseado no workload
- Lambda: Aumentar memory para processos CPU-intensivos
- S3: Use multipart upload para arquivos grandes