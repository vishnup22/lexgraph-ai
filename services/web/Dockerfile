# syntax=docker/dockerfile:1
# Static UI served by unprivileged nginx, which also proxies /api to the API service so the
# browser sees one origin (session cookie + CSRF header). Build from services/web.
FROM node:24-alpine AS build
RUN corepack enable
WORKDIR /web
COPY package.json pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile
COPY . .
RUN pnpm build

FROM nginxinc/nginx-unprivileged:1.29-alpine
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /web/dist /usr/share/nginx/html
EXPOSE 8080
