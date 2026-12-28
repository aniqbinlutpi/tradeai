# Imej Freqtrade rasmi (multi-arch: amd64 + arm64, jadi jalan di Raspberry Pi OS 64-bit)
# ditambah halaman Fiboniq Desk ke dalam folder FreqUI.
# Semua langkah sebagai ftuser (user lalai imej): freqtrade dipasang dalam site-packages ftuser.
ARG FT_VERSION=2026.11
FROM freqtradeorg/freqtrade:${FT_VERSION}

COPY --chown=ftuser:ftuser dashboard/positions.html /tmp/positions.html
RUN UI="$(python -c 'import freqtrade, os; print(os.path.dirname(freqtrade.__file__))')/rpc/api_server/ui/installed" \
 && mkdir -p "$UI" \
 && cp /tmp/positions.html "$UI/positions.html" \
 && rm /tmp/positions.html \
 && echo "Fiboniq Desk -> $UI"
