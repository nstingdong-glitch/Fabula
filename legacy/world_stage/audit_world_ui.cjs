'use strict';
/* Use Node's Unicode tables to reject both literals and encoded pictographs. */
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '..');
const web = path.join(root, 'web');
const files = [
  path.join(web, 'world-stage.js'),
  path.join(web, 'world-stage.css'),
];
const emoji = /[\p{Extended_Pictographic}\p{Emoji_Presentation}\uFE0F\u20E3]/u;
const escaped = /\\u(?:\{([\da-fA-F]{1,6})\}|([\da-fA-F]{4}))/g;
const findings = [];
for (const file of files) {
  const name = path.relative(root, file);
  const source = fs.readFileSync(file, 'utf8');
  for (const [index, line] of source.split(/\r?\n/).entries()) {
    const decoded = line.replace(escaped, (match, wide, narrow) => {
      const value = parseInt(wide || narrow, 16);
      return value <= 0x10ffff ? String.fromCodePoint(value) : match;
    });
    const found = decoded.match(emoji);
    if (found) findings.push({ name, line: index + 1, character: found[0] });
    if (file.endsWith('.js') && /['"`](?:https?:)?\/\//i.test(line)) {
      findings.push({ name, line: index + 1, issue: 'external resource URL' });
    }
  }
}
console.log(JSON.stringify({ files: files.length, findings }, null, 2));
process.exitCode = findings.length ? 1 : 0;
