# #!/bin/sh

# # Wait for Redis to be ready
# echo "Waiting for Redis..."
# while ! nc -z redis 6379; do
#   sleep 0.1
# done
# echo "Redis started"

# # Wait for database to be ready
# echo "Waiting for database..."
# while ! nc -z db 5432; do
#   sleep 0.1
# done
# echo "Database started"

# # Start Celery worker
# celery -A backend.celery_app worker --pool=solo --loglevel=info

cat > celery-worker-start.sh << 'EOF'
#!/bin/sh

# Wait for services to be ready
echo "Waiting for services..."
sleep 15
echo "Services started"

# Start Celery worker
celery -A backend.celery_app worker --pool=solo --loglevel=info
EOF