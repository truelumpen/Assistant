# The computer manager: starts and stops users' computers. See manager.py.
FROM python:3.12-slim
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt
WORKDIR /opt/manager
COPY manager.py .
CMD ["uvicorn", "manager:app", "--host", "0.0.0.0", "--port", "8200"]
