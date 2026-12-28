# FROM python:3.11-slim

# ENV PYTHONDONTWRITEBYTECODE 1
# ENV PYTHONUNBUFFERED 1

# WORKDIR /app

# RUN apt-get update && apt-get install -y \
#     build-essential \
#     libpq-dev \
#     && rm -rf /var/lib/apt/lists/*

# COPY worknest_backend/requirements.txt .
# RUN pip install --no-cache-dir -r requirements.txt

# RUN pip install --no-cache-dir daphne


# COPY . .


# RUN mkdir -p /app/worknest_backend/staticfiles /app/worknest_backend/media

# EXPOSE 8000


FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE 1
ENV PYTHONUNBUFFERED 1

WORKDIR /app

# Install required system dependencies including netcat + curl
RUN apt-get update && apt-get install -y \
    build-essential \
    libpq-dev \
    netcat-traditional \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Install Python dependencies
COPY worknest_backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Install Daphne explicitly
RUN pip install --no-cache-dir daphne

# Copy project
COPY . .

# Create static and media dirs
RUN mkdir -p /app/worknest_backend/staticfiles /app/worknest_backend/media

EXPOSE 8000

# docker-compose.yml uses its own commands instead.
CMD ["bash", "/app/worknest_backend/worknest_backend/start.sh"]
