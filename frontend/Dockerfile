# Default registry is Docker Hub. CI passes BASE_REGISTRY from the pre-pull step output.
# The digests are the multi-arch indexes and match any byte-identical copy of these tags.
# Bump: docker buildx imagetools inspect docker.io/library/node:24-alpine
# Bump: docker buildx imagetools inspect docker.io/library/nginx:1.28-alpine
ARG BASE_REGISTRY=docker.io/library
FROM ${BASE_REGISTRY}/node:24-alpine@sha256:deb5d6677935319519001805859a80efb24b45a7e9e291f574809f3b938eba6f AS build

WORKDIR /app

COPY package.json package-lock.json ./
RUN npm ci

COPY . .
RUN npm run build

FROM ${BASE_REGISTRY}/nginx:1.28-alpine@sha256:a8b39bd9cf0f83869a2162827a0caf6137ddf759d50a171451b335cecc87d236 AS runtime

COPY nginx.conf.template /etc/nginx/nginx.conf.template
COPY security-headers.conf /etc/nginx/security-headers.conf
COPY --from=build /app/dist /usr/share/nginx/html

# Compose points BACKEND_HOST at the backend service; Helm overrides it with
# the release's backend Service name. Rendered into /tmp at container start so
# the root filesystem can stay read-only.
ENV BACKEND_HOST=backend \
    BACKEND_PORT=8000

USER nginx

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
    CMD wget -q -O /dev/null http://127.0.0.1:8080/ || exit 1

# The stock entrypoint scripts tune /etc/nginx/conf.d, which is not used here
# and may be read-only. Render the template ourselves and exec nginx.
ENTRYPOINT []
CMD ["/bin/sh", "-c", "envsubst '${BACKEND_HOST} ${BACKEND_PORT}' < /etc/nginx/nginx.conf.template > /tmp/nginx.conf && exec nginx -c /tmp/nginx.conf -g 'daemon off;'"]