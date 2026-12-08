# Prompt search (GEPA) for role skills, ops/benchmark/skillsearch.py. Build on the rig:
#   docker build -t gflo-gepa -f ops/benchmark/images/gepa.Dockerfile ops/benchmark/images
FROM python:3.13-slim
RUN pip install --no-cache-dir gepa==0.1.4
