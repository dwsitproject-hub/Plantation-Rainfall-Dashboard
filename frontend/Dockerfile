# Plantation Rainfall Dashboard - frontend image (static pages served by nginx).
# Build context: the frontend/ folder.  Set BACKEND_URL to the backend's address.
# Stage 1: stamp CSS/JS links with content hashes (browser caching, see nginx config).
FROM python:3.12-alpine AS site
WORKDIR /site
# Copy only the site itself (never this Dockerfile or the nginx folder).
COPY *.html ./
COPY css/ css/
COPY js/ js/
COPY inhouse/ inhouse/
COPY admin/ admin/
COPY account/ account/
COPY nginx/stamp_assets.py /tmp/stamp_assets.py
RUN python /tmp/stamp_assets.py /site

FROM nginx:1.27-alpine

# One backend (BACKEND_URL), or every backend node for high availability (BACKEND_SERVERS,
# host:port list, e.g. the ALB internal listener's two zone addresses): see
# nginx/40-backend-upstream.sh, which writes the upstream at container start.
ENV BACKEND_URL=http://backend:8000 \
    BACKEND_SERVERS= \
    BACKEND_KEEPALIVE_TIMEOUT=10s
# Proxies allowed to report the visitor's IP (comma separated), and the header they use:
# X-Real-IP from a host nginx, X-Forwarded-For from the ALB.
ENV TRUSTED_PROXY_CIDR=127.0.0.1/32 \
    REAL_IP_HEADER=X-Real-IP

RUN rm -f /etc/nginx/conf.d/default.conf
COPY nginx/default.conf.template /etc/nginx/templates/default.conf.template
COPY --chmod=755 nginx/40-backend-upstream.sh /docker-entrypoint.d/40-backend-upstream.sh
COPY --from=site /site/ /usr/share/nginx/html/

EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --start-interval=2s --retries=3 \
    CMD wget -q -O /dev/null http://127.0.0.1:8080/health || exit 1
