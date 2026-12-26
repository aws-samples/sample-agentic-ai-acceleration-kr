# syntax=docker/dockerfile:1.14
FROM node:26-trixie-slim AS builder
WORKDIR /app

COPY --chmod=644 package.json yarn.lock ./
# Node 25+ ships neither corepack nor yarn, so install the yarn that
# package.json's packageManager names.
RUN npm install -g --no-fund --no-audit yarn@1.22.22 && yarn install --frozen-lockfile

COPY --chmod=u=rwX,go=rX . .
# All replicas use the same Next.js deployment ID for build and navigation.
RUN node -p "'NEXT_DEPLOYMENT_ID=' + require('node:crypto').randomUUID()" > .env.production && yarn build

FROM gcr.io/distroless/nodejs26-debian13:nonroot AS runner
WORKDIR /app
ENV NODE_ENV=production

COPY --from=builder /app/package.json /app/yarn.lock ./
COPY --from=builder /app/node_modules ./node_modules
# `.next` is the one directory Next writes at runtime (its cache), so it alone
# belongs to the unprivileged user the server runs as.
COPY --from=builder --chown=65532:65532 /app/.next ./.next
COPY --from=builder /app/public ./public
COPY --from=builder /app/next.config.ts ./next.config.ts
COPY --from=builder /app/.env.production ./

EXPOSE 3000
# Next directly, not `yarn start`: the runner has no yarn, and without a wrapper
# process the server gets ECS's SIGTERM itself.
CMD ["node_modules/next/dist/bin/next", "start"]
