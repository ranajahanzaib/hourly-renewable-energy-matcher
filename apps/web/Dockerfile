FROM node:22-alpine AS web
RUN corepack enable
WORKDIR /workspace
COPY pnpm-workspace.yaml pnpm-lock.yaml ./
COPY apps/web/package.json ./apps/web/package.json
RUN pnpm install --frozen-lockfile
COPY apps/web ./apps/web
ARG NEXT_PUBLIC_API_URL=http://localhost:8000
ENV NEXT_PUBLIC_API_URL=${NEXT_PUBLIC_API_URL}
RUN pnpm --dir apps/web build
EXPOSE 3000
CMD ["pnpm", "--dir", "apps/web", "start", "--", "--hostname", "0.0.0.0", "--port", "3000"]
