FROM ubuntu:24.04@sha256:2cdbdced2e493da98397988c0b9d4da21e8d4e4294a9bda51ee17d2df95e246a AS node-probe
ENV TZ=UTC
# Node has to start before Playwright can install its own dependencies.
RUN apt-get update && \
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      libc6 libgcc-s1 libstdc++6 libatomic1 ca-certificates && \
    rm -rf /var/lib/apt/lists/* /var/cache/apt/*
COPY node /usr/local/bin/node
COPY npm /opt/npm
RUN ln -s /opt/npm/bin/npm-cli.js /usr/local/bin/npm && \
    ldd /usr/local/bin/node > /tmp/node-libs && cat /tmp/node-libs && \
    ! grep -q 'not found' /tmp/node-libs && grep -q 'libatomic.so.1 =>' /tmp/node-libs && \
    test "$(node -v)" = v26.13.1 && test "$(npm -v)" = 11.20.0 && \
    node -e 'console.log("Node probe passed", process.version, process.arch)' && \
    rm -rf /tmp/node-libs /root/.npm

FROM node-probe AS browsers
ARG INPUTS
LABEL lantern.inputs=$INPUTS
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/browsers
COPY playwright-core /opt/playwright-core
RUN DEBIAN_FRONTEND=noninteractive node /opt/playwright-core/cli.js install --with-deps chromium webkit && \
    chmod -R a+rX /opt/browsers && \
    rm -rf /var/lib/apt/lists/* /var/cache/apt/* /root/.cache
ENV HOME=/tmp
WORKDIR /suite
