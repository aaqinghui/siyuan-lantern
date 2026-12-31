FROM ubuntu:24.04@sha256:2cdbdced2e493da98397988c0b9d4da21e8d4e4294a9bda51ee17d2df95e246a
ARG INPUTS
LABEL lantern.inputs=$INPUTS
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/browsers TZ=UTC HOME=/tmp
COPY node /usr/local/bin/node
COPY npm /opt/npm
COPY playwright-core /opt/playwright-core
RUN ln -s /opt/npm/bin/npm-cli.js /usr/local/bin/npm && \
    test "$(node -v)" = v26.13.1 && test "$(npm -v)" = 11.20.0 && \
    node /opt/playwright-core/cli.js install --with-deps chromium webkit && \
    rm -rf /var/lib/apt/lists/* /var/cache/apt/* /tmp/.npm
WORKDIR /suite
