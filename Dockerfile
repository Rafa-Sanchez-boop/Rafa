FROM python:3.12-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg nodejs && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY rafa_opening_close.py rafa_market_microstructure.py kalshi_bot.py rafa_mid5m_ai.py btc_assistant.py rafa_trader_study.py rafa_trader_supervisor.py rafa_trader_ingest.py rafa_trader_library.py rafa_auto_kalshi.py rafa_auto_dashboard.py rafa_auto_rr_shadow.py .
COPY rafa_panel_patterns.js .
ENV PYTHONUNBUFFERED=1
CMD ["python", "-u", "rafa_trader_supervisor.py"]

