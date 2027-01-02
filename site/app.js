import { loadPyodide } from './pyodide/pyodide.mjs';

const $ = id => document.getElementById(id);
const make = (tag, text, className) => { const e = document.createElement(tag); if (text) e.textContent = text; if (className) e.className = className; return e; };
const OK = '<svg viewBox="0 0 12 12" aria-hidden="true"><path d="M2 6.5 5 9.5 10 3"/></svg>';
const BROKEN = '<svg viewBox="0 0 12 12" aria-hidden="true"><path d="M2.5 2.5l7 7M9.5 2.5l-7 7"/></svg>';
const FIRST = 'fpl-assistant/page/home';
const broken = new Set([FIRST]), redraw = [];
let python, total = 0, mornings = 0, before = { issues: [], waiting: 0 };

// The build makes this list from projects.toml, so the page and the program always agree.
const projects = await fetch('checks.json').then(answer => answer.ok ? answer.json() : {}).catch(() => ({}));
for (const [project, checks] of Object.entries(projects)) {
  const row = make('li'); row.append(make('b', project));
  for (const check of checks) {
    const id = `${project}/${check}`, button = make('button', '', 'check'), name = check === 'tests' ? 'tests' : check === 'page/home' ? 'website' : check.slice(5);
    button.type = 'button'; button.dataset.id = id;
    const draw = () => { const off = broken.has(id); button.innerHTML = off ? BROKEN : OK; button.append(name); button.classList.toggle('broken', off); button.setAttribute('aria-label', `${off ? 'Fix' : 'Break'} ${project}, ${name}`); };
    button.onclick = () => { broken.has(id) ? broken.delete(id) : broken.add(id); draw(); };
    draw(); redraw.push(draw); row.append(button); total++;
  }
  $('projects').append(row);
}

const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
const list = keys => keys.length < 3 ? keys.join(' and ') : `${keys.slice(0, -1).join(', ')} and ${keys.at(-1)}`;

// The words above the board. Everything they say is read from what the program did.
function explain(now, trouble) {
  const old = Object.fromEntries(before.issues.map(i => [i.key, i]));
  const created = now.issues.filter(i => !old[i.key]).map(i => i.key);
  const closed = now.issues.filter(i => i.done && !old[i.key]?.done).map(i => i.key);
  const open = now.issues.filter(i => !i.done).map(i => i.key);
  const unsure = now.calls.find(c => c.what === 'create' && !c.answered);
  const lostNote = now.calls.find(c => c.what === 'comment' && !c.answered);
  const found = before.waiting && now.calls.find(c => c.what === 'search' && c.found.length)?.found[0];
  const created_now = now.calls.some(c => c.what === 'create' && c.answered);
  if (trouble === 'offline') return ['Nothing could be checked, so nothing is called broken.',
    'The program first asked two unrelated sites. They did not answer either, so the problem is its own connection. After two mornings like this, it makes an issue about itself when it can reach Jira again.', 'Set it back to "Nothing" and run the next morning.'];
  if (trouble === 'jira') return now.waiting
    ? ['Jira is down. The result is kept.', `${plural(now.waiting, 'message waits', 'messages wait')} for the next run. The results were saved before the program tried to reach Jira, so nothing is lost.`, 'Run the next morning to see them arrive.']
    : ['Jira is down, but there was nothing to tell it.', 'Every check was OK, and no issue was open.'];
  if (unsure) return ['Jira made the issue. The program does not know that.', 'The answer got lost on the way back. The program searched at once, but Jira\'s search was still behind. It now waits instead of trying again blindly.'];
  if (lostNote) return [`The comment on ${lostNote.key} was saved, but the answer got lost.`, now.waiting ? 'The program will look for the comment before it writes it again.' : 'The program looked for the comment before writing it again, and found it. So it is there only once.'];
  if (found && !created_now && !closed.includes(found)) return [`It searched first, and found ${found}.`, `The program did not make a second issue. It kept the one that was already there, and added a comment because the failure is still there.`, 'Now fix the check by pressing it again, and run the next morning.'];
  if (closed.length && closed.length === created.length && !open.length && created.length) return [`It told Jira the whole story, and closed ${list(closed)}.`, 'The problem was over before Jira could hear about it. The issue is still made, so the history is complete.'];
  if (closed.length) return [`It works again, and ${list(closed)} ${closed.length === 1 ? 'is' : 'are'} closed.`, open.length ? `${list(open)} ${open.length === 1 ? 'is' : 'are'} still open.` : 'No one had to remember to close it.', open.length ? '' : 'Try something else: break a few more, or take the program offline for two mornings.'];
  if (created.length) return [open.length > created.length ? `${plural(created.length, 'new issue')}. ${open.length} are open now.` : `${plural(created.length, 'failure')}, ${plural(created.length, 'issue')}.`, 'Open an issue in Jira below to read what it says. Run another morning without fixing anything, and it gets a comment instead of a new issue.'];
  if (open.length) return [`Still failing. Still ${plural(open.length, 'issue')}.`, 'An open issue gets one comment a day, and never a copy.', 'Fix the check by pressing it again, and run the next morning.'];
  return [`${total} of ${total} checks are OK.`, 'There is nothing to report, so Jira hears nothing.', 'Break something and run the next morning.'];
}

function callText(c) {
  if (c.what === 'search') return !c.answered ? 'Searched for the issue. No answer.' : c.found.length ? `Searched for the issue, and found ${list(c.found)}.` : 'Searched for an issue about this failure. Found none.';
  if (c.what === 'create') return c.answered ? `Created ${c.key}.` : 'Asked Jira to create an issue. No answer.';
  if (c.what === 'comment') return c.answered ? `Wrote a comment on ${c.key}.` : `Wrote a comment on ${c.key}. No answer.`;
  if (c.what === 'look for comment') return `Checked if the comment was already on ${c.key}.`;
  return `Closed ${c.key}.`;
}

function card(issue) {
  const box = make('article', '', 'issue');
  if (!before.issues.some(i => i.key === issue.key && i.done === issue.done)) box.classList.add('new');
  const title = make('strong'); title.append(...issue.title.split(/(?<=\/)/).flatMap((part, n) => n ? [make('wbr'), part] : [part]));
  box.append(make('span', issue.key, 'key'), title);
  if (!issue.known) box.append(make('span', 'The program has not heard about this one', 'unsure'));
  const more = make('details'); more.append(make('summary', issue.comments.length ? plural(issue.comments.length, 'comment') : 'What it says'));
  for (const text of issue.text) more.append(make('p', text));
  for (const text of issue.comments) more.append(make('p', `Comment: ${text}`));
  box.append(more); return box;
}

// Confluence has its own tags for coloured boxes and labels. Here they become ordinary HTML.
function confluence(storage) {
  const html = storage
    .replace(/<ac:structured-macro ac:name="status"><ac:parameter ac:name="colour">(\w+)<\/ac:parameter><ac:parameter ac:name="title">([^<]*)<\/ac:parameter><\/ac:structured-macro>/g, '<span class="badge $1">$2</span>')
    .replace(/<ac:structured-macro ac:name="(\w+)"><ac:rich-text-body>(.*?)<\/ac:rich-text-body><\/ac:structured-macro>/g, '<div class="box $1">$2</div>');
  const page = new DOMParser().parseFromString(html, 'text/html').body;
  for (const link of page.querySelectorAll('a[href^="#"]')) link.replaceWith(link.textContent);
  for (const link of page.querySelectorAll('a')) { link.target = '_blank'; link.rel = 'noopener noreferrer'; }
  return page.childNodes;
}

function show(now, trouble) {
  const [headline, why, next] = explain(now, trouble);
  $('day').textContent = `Morning ${mornings}`;
  $('headline').textContent = headline.replace(/DEMO-/g, 'DEMO\u2011'); $('why').textContent = why; $('next').textContent = next ?? ''; $('next').hidden = !next;
  for (const id of ['todo', 'done']) $(id).replaceChildren(...now.issues.filter(i => i.done === (id === 'done')).reverse().map(card));
  $('count').textContent = now.issues.length ? `${plural(now.issues.length, 'issue')} made in ${plural(mornings, 'morning')}` : 'no issues';
  $('calls').replaceChildren(...(now.calls.length ? now.calls.map(c => make('li', callText(c).replace(/DEMO-/g, 'DEMO\u2011'), c.answered ? '' : 'bad')) : [make('li', 'Nothing was sent.')]));
  $('log').hidden = false;
  $('page').replaceChildren(...confluence(now.page)); $('status').hidden = !now.page; $('stale').hidden = !now.page.length || now.page !== before.page;
  before = now; $('reset').hidden = false;
}

$('controls').onsubmit = event => {
  event.preventDefault();
  const trouble = document.querySelector('[name=trouble]:checked').value;
  mornings++;
  show(JSON.parse(watch.morning(JSON.stringify([...broken]), trouble)), trouble);
  document.querySelector('[name=trouble][value=""]').checked = true;
  if (innerWidth <= 880) $('verdict').scrollIntoView({ behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
};

let watch, visits = 0;
const open = () => { watch = python.runPython(`Playground('/data/${++visits}')`); };
$('reset').onclick = () => {
  open(); mornings = 0; before = { issues: [], waiting: 0 };
  broken.clear(); broken.add(FIRST); redraw.forEach(draw => draw());
  document.querySelector('[name=trouble][value=lost]').checked = true;
  $('day').textContent = start.day; $('headline').textContent = start.headline; $('why').textContent = start.why;
  $('count').textContent = 'no issues';
  for (const id of ['todo', 'done', 'calls', 'page']) $(id).replaceChildren();
  for (const id of ['next', 'log', 'status', 'reset']) $(id).hidden = true;
  $('run').focus();
};
function failed() {
  $('run').textContent = 'Python could not start';
  $('headline').textContent = 'The program has not started in this browser.';
  $('why').textContent = 'Reload the page to try again, or see the pictures and the code on GitHub.';
}
const start = { day: $('day').textContent, headline: $('headline').textContent, why: $('why').textContent };
const slow = setTimeout(failed, 30000); // a slow connection can still finish after this
try {
  const program = fetch('portfolio_watch.zip').then(answer => { if (!answer.ok) throw new Error(answer.status); return answer.arrayBuffer(); });
  python = await loadPyodide({ indexURL: new URL('pyodide/', import.meta.url).href });
  python.unpackArchive(await program, 'zip', { extractDir: '/app' });
  python.runPython("import sys; sys.path.insert(0, '/app')\nfrom portfolio_watch.playground import Playground");
  if (!total) throw new Error('The list of checks is missing');
  open();
  clearTimeout(slow);
  $('headline').textContent = start.headline; $('why').textContent = start.why;
  $('run').textContent = 'Run the next morning'; $('run').disabled = false;
} catch (error) {
  console.error(error); clearTimeout(slow); failed();
}
