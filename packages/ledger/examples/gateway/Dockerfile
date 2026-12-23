# The ledger's check service, built from this repository. Build context is
# packages/ (services.yml); @moltrust/x402 comes from npm, pinned by the lock.
FROM node:22-alpine
WORKDIR /srv/ledger
COPY ledger/package.json ledger/package-lock.json ./
RUN npm ci --omit=dev --omit=optional --ignore-scripts --no-audit --no-fund
COPY ledger/*.js ./
RUN mkdir /data && chown node:node /data
VOLUME /data
USER node
ENTRYPOINT ["node", "cli.js"]
