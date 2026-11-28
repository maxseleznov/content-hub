FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TZ=Europe/Kyiv
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY hub ./hub
# The program runs as an ordinary user, not as root; only /data is writable for it
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin hub && mkdir /data && chown hub /data
USER hub
VOLUME ["/data"]
