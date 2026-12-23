'use strict';
// Stands in for your API behind the gateway: 200, or 404 under /missing.
require('http').createServer((req, res) => {
  const status = req.url.startsWith('/missing') ? 404 : 200;
  res.writeHead(status, { 'content-type': 'application/json' });
  res.end(`${JSON.stringify({ app: true, status })}\n`);
}).listen(3000);
