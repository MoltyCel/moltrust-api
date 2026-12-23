# The ledger's check service. Build context is packages/ of this repository,
# because the ledger takes @moltrust/x402 from there (services.yml).
FROM node:22-alpine
WORKDIR /srv/ledger
COPY x402 /srv/x402
COPY ledger/package.json ledger/package-lock.json ./
RUN npm ci --omit=dev --ignore-scripts --no-audit --no-fund
COPY ledger/*.js ./
RUN mkdir /data && chown node:node /data
VOLUME /data
USER node
ENTRYPOINT ["node", "cli.js"]
