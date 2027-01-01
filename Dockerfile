FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN mkdir -p Saved_Reports Session_Cache && chmod -R 777 /app
EXPOSE 7860
CMD ["gunicorn", "-w", "1", "--threads", "8", "--timeout", "180", "-b", "0.0.0.0:7860", "app:app"]
