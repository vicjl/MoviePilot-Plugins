const fs = require('fs');
const path = require('path');
const folder = path.resolve(__dirname, '../dist/assets');
let files = fs.readdirSync(folder);
const entry = fs.readFileSync(path.join(folder, 'remoteEntry.js'), 'utf8');
if (entry.includes('__v__css__')) throw new Error('Unresolved federation CSS placeholder');
// Some Windows builds leave previous hashed chunks behind. Keep only the
// current entry graph and Vite's empty input chunk, never unrelated files.
const reachable = new Set();
function visit(file) {
  if (reachable.has(file)) return;
  if (!fs.existsSync(path.join(folder, file))) throw new Error('Missing asset: ' + file);
  reachable.add(file);
  const source = fs.readFileSync(path.join(folder, file), 'utf8');
  for (const match of source.matchAll(/["'`](?:\.\/)?([\w.-]+\.(?:js|css))["'`]/g)) visit(match[1]);
}
visit('remoteEntry.js');
for (const file of files.filter(name => /^index-[\w-]+\.js$/.test(name) && fs.statSync(path.join(folder, name)).size === 0)) reachable.add(file);
const obsolete = files.filter(file => !reachable.has(file) && /^(?:__federation_expose_(?:Page|Dashboard|Config)|(?:_virtual_)?__federation_fn_import|JsonRender|overview|api|index)-[\w-]+\.(?:js|css)$/.test(file));
for (const file of obsolete) fs.unlinkSync(path.join(folder, file));
files = fs.readdirSync(folder);
if (obsolete.length) console.log('Removed ' + obsolete.length + ' obsolete generated chunks');
for (const file of files.filter(name => name.endsWith('.css'))) {
  const css = fs.readFileSync(path.join(folder, file), 'utf8');
  const rules = css.matchAll(/([^{}]+)\{[^{}]*\}/g);
  for (const [, selector] of rules) {
    if (/^\s*(?:from|to|[\d.]+%)/.test(selector)) continue;
    for (const part of selector.split(',')) {
      if (!/^\s*(?:#nexus-(?:live|config)-root\b|\.nexus-(?:metrics-root|feedback|members-dialog|api-site-dialog)\b)/.test(part)) throw new Error('Unscoped remote CSS: ' + part);
    }
  }
}
for (const file of files.filter(name => name.endsWith('.js'))) {
  const source = fs.readFileSync(path.join(folder, file), 'utf8');
  for (const match of source.matchAll(/["'`](\.\/[^"'`]+\.js)["'`]/g)) {
    if (!fs.existsSync(path.resolve(folder, match[1]))) throw new Error('Broken module path in ' + file + ': ' + match[1]);
  }
}
for (const name of ['Page','Config','Dashboard']) if (!entry.includes('./' + name)) throw new Error('Missing federation export: ' + name);
console.log('Federation entry, exports and CSS isolation verified');
