FROM python:3.11-slim

WORKDIR /app
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY main.py /app/main.py

EXPOSE 5002
CMD ["python", "main.py", "--values-dir", "/data/values", "--listen", "0.0.0.0:5002"]
