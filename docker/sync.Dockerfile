FROM rclone/rclone@sha256:7cbeec24a44f206067597c0368be4de90ae19a64d5113c7d1938bd737a81e466

WORKDIR /app

COPY sync/sync.sh /app/sync.sh
COPY sync/filter-rules.txt /app/filter-rules.txt

RUN chmod +x /app/sync.sh && mkdir -p /var/log/rclone

ENTRYPOINT ["/bin/sh", "/app/sync.sh"]
