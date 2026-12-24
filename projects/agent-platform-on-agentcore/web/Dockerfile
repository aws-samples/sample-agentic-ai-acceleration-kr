FROM node:26-slim AS builder
WORKDIR /app

COPY package.json yarn.lock ./
# Node 25+ ships neither corepack nor yarn, so install the yarn that
# package.json's packageManager names.
RUN npm install -g --no-fund --no-audit yarn@1.22.22 && yarn install --frozen-lockfile

COPY . .
RUN yarn build

FROM node:26-slim AS runner
WORKDIR /app
ENV NODE_ENV=production

COPY --from=builder /app/package.json /app/yarn.lock ./
COPY --from=builder /app/node_modules ./node_modules
# `.next` is the one directory Next writes at runtime (its cache), so it alone
# belongs to the unprivileged user the server runs as.
COPY --from=builder --chown=node:node /app/.next ./.next
COPY --from=builder /app/public ./public
COPY --from=builder /app/next.config.ts ./next.config.ts

USER node
EXPOSE 3000
# Next directly, not `yarn start`: the runner has no yarn, and without a wrapper
# process the server gets ECS's SIGTERM itself.
CMD ["node_modules/.bin/next", "start"]
