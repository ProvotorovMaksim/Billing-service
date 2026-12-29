FROM scratch AS wheels
FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app
COPY requirements.txt .
RUN --mount=type=bind,from=wheels,target=/wheels pip install --find-links=/wheels --no-cache-dir -r requirements.txt
COPY --chown=65532:65532 . .
USER 65532:65532
EXPOSE 8008
ENTRYPOINT ["sh","entry.sh"]
CMD ["uvicorn","main:app","--host","0.0.0.0","--port","8008","--no-access-log","--no-proxy-headers"]
