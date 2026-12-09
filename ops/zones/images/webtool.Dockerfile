# Web tools of the research zone (unit 08). Build on the rig: docker build -t gflo-webtool -f ops/zones/images/webtool.Dockerfile ops/zones
FROM python:3.13-slim
RUN useradd -u 10001 -m web
COPY webtool.py /opt/webtool.py
USER web
ENTRYPOINT ["python", "-I", "/opt/webtool.py"]
