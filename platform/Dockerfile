FROM node:26-alpine@sha256:5f34ae846dc28d3666d2929d94301a3cf79ca946c36f467525ee869dfb171e33 AS ui
WORKDIR /src
COPY package*.json ./
RUN npm ci --ignore-scripts --no-audit
COPY admin ./admin
COPY LICENSE ./LICENSE
COPY vite.config.ts tsconfig.json ./
RUN ./node_modules/.bin/vue-tsc --noEmit && ./node_modules/.bin/vite build
FROM golang:1.27-alpine@sha256:8a75a689dd0c842764e6df05ff6d8a06fd2c2824f3668352f747bef28e6b39fa AS server
RUN apk add --no-cache build-base
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY *.go ./
COPY tools/notices.go ./tools/notices.go
RUN go run tools/notices.go && go test -tags sqlite_fts5 ./... && go build -buildvcs=false -tags sqlite_fts5 -trimpath -ldflags="-s -w" -o /lantern .
FROM alpine:3.25@sha256:deacde40308b959536d03736c06b3d40e090189155a25fe244ec5c606cf9dc2e AS loader
RUN mkdir -p /volumes/data /volumes/guard /volumes/backups && chmod 700 /volumes/*
FROM scratch
WORKDIR /app
COPY --chown=10001:10001 --from=loader /volumes/ /
COPY --from=loader /lib/ld-musl-*.so.1 /lib/
COPY --from=ui /src/dist/admin ./dist/admin
COPY --from=server /lantern /app/lantern
COPY reader ./reader
COPY --from=ui /src/artifacts/NOTICE-ui.txt /licenses/NOTICE-ui.txt
COPY --from=server /src/artifacts/NOTICE-go.txt /licenses/NOTICE-go.txt
COPY verification/NOTICE-musl.txt /licenses/NOTICE-musl.txt
COPY LICENSE /licenses/NOTICE-project.txt
ENV DATA_DIR=/data GUARD_DIR=/guard BACKUP_DIR=/backups LISTEN=0.0.0.0:8844
USER 10001:10001
ENTRYPOINT ["/app/lantern"]
