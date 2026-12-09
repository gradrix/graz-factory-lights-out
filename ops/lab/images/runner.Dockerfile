# Lab-zone check runner (unit 09): ansible-core and the home-lab collections, no model, no shell for models.
# Runs ops/lab/runner.py as the user who owns the SSH key (UID build arg), so ssh accepts the mounted ~/.ssh.
#   docker build -t gflo-lab-runner --build-arg UID=$(id -u) -f ops/lab/images/runner.Dockerfile ops/lab
FROM python:3.12-slim
ARG UID=1000
RUN apt-get update && apt-get install -y --no-install-recommends git openssh-client && rm -rf /var/lib/apt/lists/* \
 && pip install --no-cache-dir ansible-core==2.17.14 \
 && useradd -m -u "$UID" runner
USER runner
RUN ansible-galaxy collection install ansible.posix==1.6.2 community.crypto community.docker==3.13.3 community.general==9.5.2 \
 && git config --global --add safe.directory '*'
WORKDIR /home/runner
