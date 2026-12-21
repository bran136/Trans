// From this directory: npm ci --ignore-scripts && node build.mjs
// The deployed reader only uses the static files, never npm or a CDN.
import { build } from 'esbuild';
import { readFileSync, writeFileSync } from 'node:fs';

const output = '../../static/vendor/codemirror/';
const result = await build({
  stdin: {
    contents: `export { EditorView, ViewPlugin, Decoration, WidgetType, keymap, placeholder } from '@codemirror/view';
      export { EditorState } from '@codemirror/state';
      export { history, historyKeymap, defaultKeymap } from '@codemirror/commands';`,
    resolveDir: process.cwd(),
  },
  format: 'esm', bundle: true, minify: true, metafile: true, target: 'es2020',
  banner: { js: '/*! CodeMirror and dependencies: see LICENSES.txt */' },
  outfile: output + 'editor.min.mjs',
});

const packages = new Set();
for (const file of Object.keys(result.metafile.inputs)) {
  const name = file.match(/^node_modules\/((?:@[^/]+\/)?[^/]+)/)?.[1];
  if (name) packages.add(name);
}
const notices = [...packages].sort().map(name => {
  const dir = 'node_modules/' + name;
  const info = JSON.parse(readFileSync(dir + '/package.json'));
  return name + ' ' + info.version + '\n' + readFileSync(dir + '/LICENSE', 'utf8').trim();
});
writeFileSync(output + 'LICENSES.txt', notices.join('\n\n') + '\n');
