# #!/bin/sh

# # Wait for database to be ready
# echo "Waiting for database..."
# while ! nc -z db 5432; do
#   sleep 0.1
# done
# echo "Database started"

# # Apply database migrations
# echo "Applying database migrations"
# python manage.py migrate

# # Collect static files
# echo "Collecting static files"
# python manage.py collectstatic --noinput

# exec "$@"

cat > entrypoint.sh << 'EOF'
#!/bin/sh

# Wait for database to be ready
echo "Waiting for database..."
sleep 10
echo "Database started"

# Apply database migrations
echo "Applying database migrations"
python manage.py migrate

# Collect static files
echo "Collecting static files"
python manage.py collectstatic --noinput

exec "$@"
EOF