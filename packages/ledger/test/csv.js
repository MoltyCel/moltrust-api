'use strict';
/**
 * A strict RFC 4180 reader for the tests, written from the grammar in section 2
 * and sharing nothing with export.js. It throws where a lenient reader would
 * guess: a bare quote, a lone CR or LF, a missing final line end.
 */
function parseCsv(text) {
  const records = [];
  let record = [];
  let i = 0;
  while (i < text.length) {
    let field = '';
    if (text[i] === '"') {
      i += 1;
      for (;;) {
        if (i >= text.length) throw new Error('quoted field not closed');
        if (text[i] !== '"') {
          field += text[i];
          i += 1;
        } else if (text[i + 1] === '"') {
          field += '"';
          i += 2;
        } else {
          i += 1;
          break;
        }
      }
    } else {
      while (i < text.length && !',\r\n"'.includes(text[i])) {
        field += text[i];
        i += 1;
      }
    }
    record.push(field);
    if (text[i] === ',') {
      i += 1;
      if (i === text.length) throw new Error('ends in a comma');
    } else if (text[i] === '\r' && text[i + 1] === '\n') {
      records.push(record);
      record = [];
      i += 2;
    } else {
      throw new Error(`unexpected ${JSON.stringify(text[i])} at ${i}`);
    }
  }
  return records;
}

module.exports = { parseCsv };
