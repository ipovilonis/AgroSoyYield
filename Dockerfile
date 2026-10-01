FROM python:3.12-slim
WORKDIR /app
COPY requirements.lock.txt .
RUN pip install --no-cache-dir -r requirements.lock.txt
COPY app ./app
COPY static ./static
RUN useradd --create-home agrosoy && mkdir /data && chown agrosoy:agrosoy /data
USER agrosoy
ENV AGROSOY_DATA_DIR=/data
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
