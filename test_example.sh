#!/bin/bash

# Script de teste completo da API
set -e

echo "🚀 Testando API de Transcrição..."

# 1. Health check
echo "1. Verificando saúde da API..."
curl -s http://localhost:8000/health | jq '.'

# 2. Criar job de upload
echo -e "\n2. Criando job de upload..."
RESPONSE=$(curl -s -X POST "http://localhost:8000/api/v1/jobs/upload" \
  -H "Content-Type: application/x-www-form-urlencoded" \
  -d "filename=teste_audio.mp3&content_type=audio/mp3&provider=gemini")

echo "$RESPONSE" | jq '.'

# Extrair job_id
JOB_ID=$(echo $RESPONSE | python3 -c "import sys, json; print(json.load(sys.stdin)['job_id'])")
UPLOAD_URL=$(echo $RESPONSE | python3 -c "import sys, json; print(json.load(sys.stdin)['upload_url'])")

echo "Job ID: $JOB_ID"
echo "Upload URL gerada com sucesso!"

# 3. Simular upload (criando arquivo de teste)
echo -e "\n3. Criando arquivo de teste..."
echo "Este é um arquivo de teste para a API" > teste_audio.mp3

# Upload para S3
echo "Fazendo upload para S3..."
curl -s -X PUT "$UPLOAD_URL" \
  -H "Content-Type: audio/mp3" \
  --data-binary @teste_audio.mp3

echo "Upload concluído!"

# 4. Verificar status inicial
echo -e "\n4. Verificando status inicial..."
curl -s "http://localhost:8000/api/v1/jobs/$JOB_ID" | jq '.'

# 5. Iniciar processamento
echo -e "\n5. Iniciando processamento..."
curl -s -X POST "http://localhost:8000/api/v1/jobs/process" \
  -H "Content-Type: application/json" \
  -d "{\"job_id\": \"$JOB_ID\"}" | jq '.'

# 6. Monitorar progresso
echo -e "\n6. Monitorando progresso..."
for i in {1..10}; do
    echo "Verificação $i/10..."
    STATUS_RESPONSE=$(curl -s "http://localhost:8000/api/v1/jobs/$JOB_ID")
    echo "$STATUS_RESPONSE" | jq '.'
    
    STATUS=$(echo "$STATUS_RESPONSE" | python3 -c "import sys, json; print(json.load(sys.stdin)['status'])" 2>/dev/null || echo "unknown")
    
    if [ "$STATUS" = "completed" ]; then
        echo "✅ Processamento concluído!"
        break
    elif [ "$STATUS" = "failed" ]; then
        echo "❌ Processamento falhou!"
        break
    fi
    
    echo "Status: $STATUS, aguardando..."
    sleep 10
done

# 7. Tentar download
echo -e "\n7. Tentando download do resultado..."
DOWNLOAD_RESPONSE=$(curl -s "http://localhost:8000/api/v1/jobs/$JOB_ID/download")
echo "$DOWNLOAD_RESPONSE" | jq '.'

# Cleanup
rm -f teste_audio.mp3

echo -e "\n🎉 Teste concluído!"
echo "Job ID para referência: $JOB_ID"
echo "Acesse http://localhost:8000/docs para documentação interativa"