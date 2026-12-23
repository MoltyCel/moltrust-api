'use strict';
/**
 * An Express app on 127.0.0.1 with a given middleware in front, and a client
 * on node:http. node:http rather than fetch: the no-network test replaces
 * globalThis.fetch to see whether anything calls it.
 */

const fs = require('fs');
const http = require('http');
const os = require('os');
const path = require('path');
const express = require('express');

async function startApp(middleware, opts) {
  const o = opts || {};
  const app = express();
  const reached = [];
  app.use(middleware);
  app.all('/{*splat}', (req, res) => {
    reached.push(req.originalUrl);
    const status = Number(req.get('x-test-status') || 200);
    res.status(status).json({ ok: true, moltrust: req.moltrust ? req.moltrust.did : null });
  });
  if (o.errorHandler) app.use(o.errorHandler);
  const server = await new Promise((resolve) => {
    const s = app.listen(0, '127.0.0.1', () => resolve(s));
  });
  const { port } = server.address();
  return {
    port,
    reached,
    close: () => new Promise((resolve) => server.close(resolve)),
  };
}

function request(port, method, urlPath, headers) {
  return new Promise((resolve, reject) => {
    const req = http.request({
      host: '127.0.0.1', port, method, path: urlPath, headers: headers || {},
    }, (res) => {
      const chunks = [];
      res.on('data', (c) => chunks.push(c));
      res.on('end', () => {
        const text = Buffer.concat(chunks).toString('utf8');
        let body = null;
        try { body = JSON.parse(text); } catch (_) { body = text; }
        resolve({ status: res.statusCode, body });
      });
    });
    req.on('error', reject);
    req.end();
  });
}

function tmpdir() {
  return fs.mkdtempSync(path.join(os.tmpdir(), 'moltrust-ledger-'));
}

function readNdjson(file) {
  if (!fs.existsSync(file)) return [];
  return fs.readFileSync(file, 'utf8').split('\n').filter(Boolean).map((l) => JSON.parse(l));
}

/** Rows a ledger has handed to a sink, for tests that do not care about files. */
function memorySink() {
  const rows = [];
  return { rows, write: (r) => rows.push(r) };
}

/** Wait until the response's finish handlers have run. */
function settle() {
  return new Promise((resolve) => setImmediate(() => setImmediate(resolve)));
}

module.exports = { startApp, request, tmpdir, readNdjson, memorySink, settle };
