FROM python:3.14-slim
WORKDIR /app
RUN groupadd --system twiggy && useradd --system --gid twiggy twiggy \
    && mkdir -p /app/var && chown twiggy:twiggy /app/var
COPY --chown=twiggy:twiggy . .
USER twiggy
ENV PORT=3001 PYTHONUNBUFFERED=1 TWIGGY_DB=/app/var/twiggy.sqlite
EXPOSE 3001
CMD ["python", "server.py"]
