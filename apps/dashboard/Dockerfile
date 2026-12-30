# Builds the dashboard and serves it with nginx.
FROM node:24-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY . .
RUN npm run build

FROM nginxinc/nginx-unprivileged:1.30-alpine
COPY nginx.conf.template /etc/nginx/templates/default.conf.template
# The names under which browsers reach the dashboard, and the address of the API.
ENV DASHBOARD_HOSTS="localhost 127.0.0.1" \
    DASHBOARD_API=http://api:8000 \
    NGINX_ENVSUBST_FILTER=^DASHBOARD_
COPY --from=build /app/dist /usr/share/nginx/html
