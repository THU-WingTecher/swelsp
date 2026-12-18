// Process-local read overlay: never changes the project's LSP config files.
// Inherited by pyright workers and tsserver through NODE_OPTIONS.
'use strict';
const fs = require('node:fs');
const path = require('node:path');
const {fileURLToPath} = require('node:url');
const mapping = JSON.parse(fs.readFileSync(process.env.SWELSP_SCOPE_OVERLAY, 'utf8'));
function mapped(value) {
    if (value instanceof URL) value = fileURLToPath(value);
    if (Buffer.isBuffer(value)) value = value.toString();
    return typeof value === 'string' ? mapping[path.resolve(value)] || value : value;
}
for (const name of ['readFileSync', 'readFile', 'existsSync', 'exists', 'statSync', 'stat', 'lstatSync', 'lstat', 'accessSync', 'access']) {
    const original = fs[name];
    fs[name] = function (filename, ...args) {
        return original.call(this, mapped(filename), ...args);
    };
}
for (const name of ['readFile', 'stat', 'lstat', 'access']) {
    const original = fs.promises[name];
    fs.promises[name] = function (filename, ...args) {
        return original.call(this, mapped(filename), ...args);
    };
}
require('node:module').syncBuiltinESMExports();
