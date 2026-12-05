# The computer manager: starts and stops users' computers. See manager.py.
FROM python:3.12-slim
RUN pip install --no-cache-dir docker==7.1.0 fastapi uvicorn httpx
WORKDIR /opt/manager
COPY manager.py .
CMD ["uvicorn", "manager:app", "--host", "0.0.0.0", "--port", "8200"]
