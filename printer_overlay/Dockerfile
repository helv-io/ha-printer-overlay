FROM alpine:3.25

ARG TARGETARCH

RUN apk add --no-cache \
      ca-certificates \
      curl \
      ffmpeg \
      font-dejavu \
      py3-pillow \
      python3 \
      tzdata

RUN case "${TARGETARCH}" in \
      amd64) GO2RTC_ARCH="amd64" ;; \
      arm64) GO2RTC_ARCH="arm64" ;; \
      *) echo "Unsupported arch: ${TARGETARCH}" && exit 1 ;; \
    esac \
    && curl -fsSL "https://github.com/AlexxIT/go2rtc/releases/latest/download/go2rtc_linux_${GO2RTC_ARCH}" -o /usr/local/bin/go2rtc \
    && chmod +x /usr/local/bin/go2rtc

WORKDIR /app
COPY scraper.py ffmpeg_wrapper.py run.sh index.html /app/
RUN chmod +x /app/scraper.py /app/ffmpeg_wrapper.py /app/run.sh

CMD ["/app/run.sh"]
