FROM python:3.14-slim
WORKDIR /app
RUN groupadd --gid 10001 twiggy && useradd --uid 10001 --gid twiggy twiggy \
    && mkdir -p /app/var && chown twiggy:twiggy /app/var
COPY . .
ENV PORT=3001 PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 TWIGGY_DB=/app/var/twiggy.sqlite
EXPOSE 3001
CMD ["python", "container_start.py"]
