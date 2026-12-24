# autonomy-browser:local — one leased, visibly operated browser per container
# (auto-8q7oe.5; design graph://c330323d-986). Build with build.sh.
#
# Branded Google Chrome (auto-8q7oe.3: it reports the Google Chrome brand like
# a normal install, for +9 MB over patchright's Chromium). Software WebGL via
# SwiftShader; no GPU passthrough. patchright knows no Chrome for ARM Linux yet,
# so there Google's own package is installed the way patchright does on Intel.
FROM python:3.12-slim-bookworm

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright \
    BROWSER_SCREEN=1920x1080x24

RUN apt-get update && apt-get install -y --no-install-recommends \
        xvfb x11vnc tini procps ca-certificates pulseaudio dbus \
        fonts-liberation fonts-dejavu-core fonts-noto-core fonts-noto-color-emoji \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir patchright==1.63.0 websockets==17.1 jeepney==0.9.0 \
    && if [ "$(dpkg --print-architecture)" = arm64 ]; then \
        python -m patchright install-deps chromium \
        && python -c 'import urllib.request as u; u.urlretrieve("https://dl.google.com/linux/direct/google-chrome-stable_current_arm64.deb", "/tmp/chrome.deb")' \
        && apt-get install -y --no-install-recommends /tmp/chrome.deb; \
    else python -m patchright install --with-deps chrome; fi \
    && rm -rf /var/lib/apt/lists/* /tmp/*

RUN useradd -m -u 1000 browser \
    && mkdir -p /profile /tmp/downloads /opt/lease \
    && chown browser:browser /profile /tmp/downloads
WORKDIR /opt/lease
COPY tools/browser_broker/__init__.py tools/browser_broker/browser_controller.py tools/browser_broker/lease_agent.py tools/browser_broker/lease_watchdog.py tools/browser_broker/notifications.py tools/browser_broker/observe.py tools/browser_broker/
COPY tools/browser_broker/image/entrypoint.sh /opt/lease/entrypoint.sh
# Chrome's "unsupported command-line flag" bar is about the flag patchright adds
# (--disable-blink-features=AutomationControlled, which keeps navigator.webdriver
# false). This managed policy hides the bar and keeps the flag. It also turns
# Google usage and crash reporting off: nobody was asked.
# Chrome's password manager is off: the broker signs in from the vault, and
# Chrome must never offer to save a password into the profile.
# The rest ends what Chrome asks Google by itself and nobody would miss. This is
# a person's browser too: searching from the address bar, website notifications,
# signing in to sites and Safe Browsing stay, and so do their connections.
COPY tools/browser_broker/image/chrome-policy.json /etc/opt/chrome/policies/managed/lease.json

USER browser
EXPOSE 7300 5900
# -g: signals reach the whole process group, so docker stop ends Chrome too.
ENTRYPOINT ["tini", "-g", "--", "/opt/lease/entrypoint.sh"]
