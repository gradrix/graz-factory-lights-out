# Deploy transport for static apps (ops/apps/ship.py). Build on the rig: docker build -t gflo-apps-rsync -f ops/apps/images/rsync.Dockerfile ops/apps/images
FROM alpine:3.22
RUN apk add --no-cache rsync openssh-client
