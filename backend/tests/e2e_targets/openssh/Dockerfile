FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
    openssh-server sudo procps vim-tiny ncurses-term && \
    rm -f /etc/ssh/ssh_host_* && \
    useradd -m -s /bin/bash -G sudo jgtqa-bash && useradd -m -s /bin/sh jgtqa-sh && \
    printf 'JanusGate QA\nAuthorized tests only\n' >/etc/ssh/qa_banner && \
    printf 'JanusGate MOTD\nStandard shell\n' >/etc/motd
COPY start.sh /start.sh
ENTRYPOINT ["sh", "/start.sh"]
