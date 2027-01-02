// Starts the built page's own Python and runs two mornings, so a broken build is never published.
import { readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

const site = resolve(process.argv[2] ?? '_site');
const { loadPyodide } = await import(pathToFileURL(`${site}/pyodide/pyodide.mjs`));
const python = await loadPyodide({ indexURL: `${site}/pyodide/` });
python.unpackArchive(new Uint8Array(await readFile(`${site}/portfolio_watch.zip`)), 'zip', { extractDir: '/app' });
python.runPython("import sys; sys.path.insert(0, '/app')\nfrom portfolio_watch.playground import Playground\nwatch = Playground('/data')");
const morning = trouble => JSON.parse(python.runPython(`watch.morning('["fpl-assistant/page/home"]', '${trouble}')`));
const first = morning('lost'), second = morning('');
if (first.waiting !== 1 || second.waiting !== 0 || second.issues.length !== 1) throw new Error('The demo gives the wrong answer');
python.runPython("watch = Playground('/again')");
const twice = [morning('lost'), morning('lost'), morning('')].at(-1);
if (twice.waiting !== 0 || twice.issues.length !== 1) throw new Error('Two lost answers in a row give the wrong answer');
console.log('The demo works: one failure, a lost answer and one issue');
