FROM rclone/rclone:latest

WORKDIR /app

COPY sync/sync.sh /app/sync.sh
COPY sync/filter-rules.txt /app/filter-rules.txt

RUN chmod +x /app/sync.sh && mkdir -p /var/log/rclone

ENTRYPOINT ["/bin/sh", "/app/sync.sh"]
