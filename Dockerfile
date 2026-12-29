FROM python:3.12-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    STREAMLIT_BROWSER_GATHER_USAGE_STATS=false \
    PORT=8501

COPY requirements.txt ./
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

COPY . .
RUN chmod +x start.sh update_all.sh && \
    python apply_verified_baseline.py && \
    python build_dynamic_dashboard.py

EXPOSE 8501 8080

CMD ["bash", "start.sh", "--no-fetch"]
