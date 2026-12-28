# Official Freqtrade image (multi-arch: amd64 + arm64, so it runs on 64-bit Raspberry Pi OS)
# plus the Fiboniq Desk page in the FreqUI folder.
# Every step runs as ftuser (the image's default user): freqtrade is installed in ftuser's site-packages.
ARG FT_VERSION=2026.11
FROM freqtradeorg/freqtrade:${FT_VERSION}

COPY --chown=ftuser:ftuser dashboard/positions.html /tmp/positions.html
RUN UI="$(python -c 'import freqtrade, os; print(os.path.dirname(freqtrade.__file__))')/rpc/api_server/ui/installed" \
 && mkdir -p "$UI" \
 && cp /tmp/positions.html "$UI/positions.html" \
 && rm /tmp/positions.html \
 && echo "Fiboniq Desk -> $UI"
