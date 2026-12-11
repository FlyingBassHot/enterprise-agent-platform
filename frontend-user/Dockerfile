# Build from the repository root so the shared renderer sources are available:
#   docker build -f frontend-user/Dockerfile -t agent-platform-user .
FROM node:22-alpine AS build
ARG NPM_REGISTRY=https://registry.npmjs.org
WORKDIR /app

# Dependencies come before sources so app edits reuse this layer.
COPY frontend/package.json frontend/package-lock.json ./frontend/
RUN cd frontend \
    && npm config set registry "$NPM_REGISTRY" \
    && npm ci --legacy-peer-deps --no-audit --no-fund

COPY frontend/ ./frontend/
COPY frontend-user/ ./frontend-user/

# One dependency tree serves both apps: the user build resolves packages through
# a node_modules symlink, exactly like the local workflow.
RUN cd frontend-user && ln -sfn ../frontend/node_modules node_modules && npm run build

FROM nginx:1.27-alpine
COPY frontend-user/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/frontend-user/dist /usr/share/nginx/html
EXPOSE 80
