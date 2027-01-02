'use strict';
// Allow `node --test tests/js` on Node builds that treat a directory argument as a module.
const fs = require('node:fs');
const path = require('node:path');
for (const name of fs.readdirSync(__dirname).sort()) {
  if (name.endsWith('.test.js')) require(path.join(__dirname, name));
}
