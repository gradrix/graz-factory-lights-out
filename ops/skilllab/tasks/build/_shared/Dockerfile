# Shared image of the build tasks (ops/skilllab/tasks/build): Node 22, Python 3, git and a headless
# Chromium with the playwright package, so the agent can run and look at what it builds.
FROM mcr.microsoft.com/playwright:v1.49.0-jammy
RUN npm install -g playwright@1.49.0 && npm cache clean --force
ENV NODE_PATH=/usr/lib/node_modules PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
WORKDIR /workspace
COPY repository/ /workspace/
CMD ["/bin/bash"]
