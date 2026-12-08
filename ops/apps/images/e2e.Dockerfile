# Browser tests for static apps (ops/apps/ship.py). Build on the rig: docker build -t gflo-apps-e2e -f ops/apps/images/e2e.Dockerfile ops/apps/images
FROM mcr.microsoft.com/playwright/python:v1.65.3-noble
RUN pip install --no-cache-dir --break-system-packages pytest==8.4.2 pytest-playwright==0.7.1
