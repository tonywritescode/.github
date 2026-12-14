// Guards reusable-node-ci.yml against the Actions dependency cache hanging
// self-hosted runners: the cache must run only on GitHub-hosted runners, the
// cache step must be time-capped, and the job must stay short.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

const workflowPath = fileURLToPath(
  new URL('../.github/workflows/reusable-node-ci.yml', import.meta.url),
);
const yaml = readFileSync(workflowPath, 'utf8');

// Split the steps list into one text chunk per `- name:` entry.
function steps() {
  const stepsIndex = yaml.indexOf('\n    steps:\n');
  assert.notEqual(stepsIndex, -1, 'job has a steps list');
  return yaml
    .slice(stepsIndex)
    .split(/\n(?=[ \t]*- name:)/)
    .slice(1)
    .map((text) => ({ name: text.match(/- name:\s*(.+)/)[1].trim(), text }));
}

function step(name) {
  const found = steps().find((s) => s.name === name);
  assert.ok(found, `step "${name}" exists`);
  return found.text;
}

const githubHostedOnly = /^\s*if:\s*runner\.environment == 'github-hosted'\s*$/m;

test('"Prepare cache directories" runs only on GitHub-hosted runners', () => {
  assert.match(step('Prepare cache directories'), githubHostedOnly);
});

test('"Cache dependency downloads" runs only on GitHub-hosted runners', () => {
  assert.match(step('Cache dependency downloads'), githubHostedOnly);
});

test('cache step is capped at 3 minutes', () => {
  assert.match(step('Cache dependency downloads'), /^\s*timeout-minutes:\s*3\s*$/m);
});

test('cache step sets SEGMENT_DOWNLOAD_TIMEOUT_MINS', () => {
  assert.match(
    step('Cache dependency downloads'),
    /^\s*SEGMENT_DOWNLOAD_TIMEOUT_MINS:\s*"?\d+"?\s*$/m,
  );
});

test('cache step uses actions/cache pinned to a full commit SHA', () => {
  assert.match(
    step('Cache dependency downloads'),
    /^\s*uses:\s*actions\/cache@[0-9a-f]{40}(\s|$)/m,
  );
});

test('test job timeout is 12 minutes or less', () => {
  const job = yaml.match(/^  test:\n([\s\S]*?)^    steps:/m);
  assert.ok(job, 'job "test" exists');
  const timeout = job[1].match(/^    timeout-minutes:\s*(\d+)\s*$/m);
  assert.ok(timeout, 'job "test" sets timeout-minutes');
  assert.ok(Number(timeout[1]) <= 12, `job timeout ${timeout[1]} is 12 or less`);
});

test('shared workflows default to vars.CI_RUNNER, falling back to StarSling', () => {
  for (const name of [
    'reusable-ci.yml',
    'reusable-node-ci.yml',
    'reusable-grok-pr-review.yml',
  ]) {
    const text = readFileSync(
      fileURLToPath(new URL(`../.github/workflows/${name}`, import.meta.url)),
      'utf8',
    );
    const fallback =
      name === 'reusable-grok-pr-review.yml'
        ? `vars.CI_RUNNER || vars.RUNS_ON || '"starsling-ubuntu-26.04-2"'`
        : `vars.CI_RUNNER || '"starsling-ubuntu-26.04-2"'`;
    assert.ok(text.includes(fallback), `${name} uses ${fallback}`);
    assert.ok(!text.includes('RUNS_ON_POOL'), `${name} does not mention RUNS_ON_POOL`);
    assert.ok(!text.includes('"ARM64"'), `${name} does not mention "ARM64"`);
  }
});

test('the release job runs on the literal StarSling label, never a variable', () => {
  const text = readFileSync(
    fileURLToPath(new URL('../.github/workflows/reusable-release.yml', import.meta.url)),
    'utf8',
  );
  assert.match(text, /^    runs-on: starsling-ubuntu-26\.04-2$/m);
  assert.ok(!/^    runs-on:.*vars\./m.test(text), 'release runs-on does not read a variable');
});

// GitHub Packages: @tonywritescode/* installs with the job's own GITHUB_TOKEN.
// No PAT, no org secret, no secrets input; everything else stays on npmjs.

// The job token can't write to Actions, so a dependency's install script that
// reads it gets at most contents: read + packages: read. Cache saves don't
// depend on actions: write (they follow cache-mode and the trigger).
const workflowText = (name) =>
  readFileSync(fileURLToPath(new URL(`../.github/workflows/${name}`, import.meta.url)), 'utf8');

test('the Dokku deploy runs only where DEPLOY_RUNS_ON says, never an input or RUNS_ON', () => {
  const lines = workflowText('reusable-dokku-deploy.yml').split('\n').filter((l) => /^\s+runs-on:/.test(l));
  assert.deepEqual(lines, [
    `    runs-on: \${{ fromJSON(vars.DEPLOY_RUNS_ON || '"starsling-ubuntu-26.04-2"') }}`,
  ]);
});

test('self-test fails closed for fork PRs: a guard job, and the checks stop before checkout', () => {
  const text = workflowText('self-test.yml');
  const job = (name) => {
    const start = text.indexOf(`\n  ${name}:\n`);
    assert.ok(start > -1, `no job ${name}`);
    const rest = text.slice(start + 1);
    const next = rest.slice(1).search(/\n  [a-z][a-z0-9-]*:\n/);
    return next === -1 ? rest : rest.slice(0, next + 1);
  };
  const guard = job('guard');
  assert.match(guard, /permissions: \{\}/);
  assert.ok(!guard.includes('actions/checkout'), 'the guard checks out nothing');
  assert.ok(!/^    if:/m.test(guard), 'the guard always runs');
  assert.match(guard, /HEAD_REPO: \$\{\{ github\.event\.pull_request\.head\.repo\.full_name \}\}/);
  assert.match(guard, /"\$\{HEAD_REPO\}" != "\$\{REPO\}"[\s\S]*exit 1/);
  for (const name of ['lint', 'test']) {
    const body = job(name);
    assert.match(body, /^    needs: guard$/m, `${name} needs guard`);
    assert.match(body, /^    if: \$\{\{ !cancelled\(\) \}\}$/m, `${name} still runs (and fails) when guard fails`);
    const stop = body.indexOf("if: needs.guard.result != 'success'");
    const checkout = body.indexOf('actions/checkout');
    assert.ok(stop > -1 && checkout > stop, `${name} stops before checkout`);
  }
});

test('workflow permissions are exactly contents: read, packages: read', () => {
  const block = yaml.match(/^permissions:\n((?:  .*\n)+)/m);
  assert.ok(block, 'workflow has a top-level permissions block');
  const perms = Object.fromEntries(
    block[1]
      .trim()
      .split('\n')
      .map((line) => line.trim().split(/:\s*/)),
  );
  assert.deepEqual(perms, { contents: 'read', packages: 'read' });
});

test('jobs do not override or widen permissions', () => {
  assert.doesNotMatch(yaml, /^ {4}permissions:/m);
});

test('workflow_call takes no secrets', () => {
  const call = yaml.match(/^  workflow_call:\n([\s\S]*?)^\S/m);
  assert.ok(call, 'workflow_call exists');
  assert.doesNotMatch(call[1], /^ {4}secrets:/m);
});

test('setup-node sends only @tonywritescode to GitHub Packages', () => {
  const text = step('Set up Node.js');
  assert.match(text, /^\s*registry-url:\s*['"]?https:\/\/npm\.pkg\.github\.com\/?['"]?\s*$/m);
  assert.match(text, /^\s*scope:\s*['"]?@tonywritescode['"]?\s*$/m);
});

function inputDefault(name) {
  const m = yaml.match(new RegExp(`^      ${name}:\\n((?:        .*\\n)+)`, 'm'));
  assert.ok(m, `input "${name}" exists`);
  const d = m[1].match(/^\s*default:\s*(.*)$/m);
  assert.ok(d, `input "${name}" has a default`);
  return d[1].trim();
}

test('install-command defaults to npm ci --ignore-scripts', () => {
  assert.equal(inputDefault('install-command'), 'npm ci --ignore-scripts');
});

test('install step gets NODE_AUTH_TOKEN from the job GITHUB_TOKEN', () => {
  assert.match(
    step('Install dependencies'),
    /^\s*NODE_AUTH_TOKEN:\s*\$\{\{\s*(secrets\.GITHUB_TOKEN|github\.token)\s*\}\}\s*$/m,
  );
});

test('install step runs with --ignore-scripts, whatever install-command says', () => {
  // npm reads NPM_CONFIG_IGNORE_SCRIPTS as --ignore-scripts for every npm call in
  // the step, so a caller's `npm ci && npm --prefix client ci` is covered too.
  assert.match(step('Install dependencies'), /^\s*NPM_CONFIG_IGNORE_SCRIPTS:\s*["']true["']\s*$/m);
});

test('install scripts run in the next step, without the token', () => {
  const names = steps().map((s) => s.name);
  assert.equal(
    names[names.indexOf('Install dependencies') + 1],
    'Run install scripts',
    '"Run install scripts" follows "Install dependencies"',
  );
  const text = step('Run install scripts');
  assert.doesNotMatch(text, /NODE_AUTH_TOKEN|GITHUB_TOKEN|github\.token|secrets\./);
  assert.doesNotMatch(text, /IGNORE_SCRIPTS|ignore-scripts/i);
  assert.match(text, /^\s*REBUILD_COMMAND:\s*\$\{\{\s*inputs\.rebuild-command\s*\}\}\s*$/m);
  assert.match(text, /^\s*working-directory:\s*\$\{\{\s*inputs\.working-directory\s*\}\}\s*$/m);
  assert.match(text, /^\s*if:\s*success\(\) && inputs\.install-command != '' && inputs\.rebuild-command != ''\s*$/m);
});

test('rebuild-command defaults to npm rebuild plus any prepare script', () => {
  assert.equal(inputDefault('rebuild-command'), 'npm rebuild && npm run prepare --if-present');
});

test('only the install step carries the token, and nothing echoes or writes it', () => {
  const holders = steps().filter((s) => /NODE_AUTH_TOKEN:\s*\$\{\{/.test(s.text));
  assert.deepEqual(holders.map((s) => s.name), ['Install dependencies']);
  assert.equal(
    (yaml.match(/secrets\.GITHUB_TOKEN|github\.token/g) ?? []).length,
    1,
    'the job token is referenced exactly once',
  );
  assert.doesNotMatch(yaml, /secrets\.(?!GITHUB_TOKEN\b)[A-Za-z_]/);
  for (const s of steps()) {
    const run = s.text.slice(s.text.search(/^\s*run:/m) >>> 0);
    assert.doesNotMatch(run, /(echo|printf|cat|tee)[^\n]*(NODE_AUTH_TOKEN|_authToken)/, `${s.name} prints the token`);
    assert.doesNotMatch(run, /(NODE_AUTH_TOKEN|_authToken)[^\n]*>/, `${s.name} writes the token to a file`);
    assert.doesNotMatch(run, /GITHUB_(ENV|OUTPUT|STATE)[^\n]*TOKEN|TOKEN[^\n]*GITHUB_(ENV|OUTPUT|STATE)/, `${s.name} exports the token`);
    assert.doesNotMatch(run, /npm\s+config\s+set|\.npmrc/, `${s.name} writes npm config`);
  }
});

test('README: least-privilege caller permissions, no --ignore-scripts workaround', () => {
  const readme = readFileSync(fileURLToPath(new URL('../README.md', import.meta.url)), 'utf8');
  const node = readme.slice(readme.indexOf('### Node CI'), readme.indexOf('### Python CI'));
  assert.match(node, /packages: read/);
  assert.match(node, /rebuild-command/);
  assert.doesNotMatch(readme, /If you don't need them, `npm ci --ignore-scripts`/);
  const example = readme.slice(readme.indexOf('### Example caller'));
  assert.match(example, /^permissions:\n  contents: read\n  packages: read\n\n/m);
  const who = readme.indexOf('### Who can call them');
  assert.notEqual(who, -1, 'README has "Who can call them"');
  const callers = readme.slice(who, readme.indexOf('\n### ', who + 1));
  assert.match(callers, /^permissions:\n  contents: read\n  packages: read\n```/m);
  assert.doesNotMatch(callers, /actions: write`? is what stores/);
  assert.doesNotMatch(readme, /keeps `actions: write`/);
});

test('README shows rebuild-command for Prisma and for a client/ package, and the reusable-ci split', () => {
  const readme = readFileSync(fileURLToPath(new URL('../README.md', import.meta.url)), 'utf8');
  const node = readme.slice(readme.indexOf('### Node CI'), readme.indexOf('### Python CI'));
  assert.match(node, /rebuild-command: npm rebuild && npm run prepare --if-present && npx prisma generate/);
  assert.match(node, /install-command: npm ci && npm --prefix client ci/);
  assert.match(node, /npm --prefix client rebuild/);
  const ciDocs = readme.slice(readme.indexOf('### `reusable-ci.yml`'), readme.indexOf('## Runners'));
  assert.match(ciDocs, /npm ci --ignore-scripts/);
  assert.match(ciDocs, /npm rebuild/);
  assert.match(ciDocs, /persist-credentials: false/);
  assert.match(ciDocs, /client[^\n]*no token|install gets no token/);
});

// reusable-ci.yml (getflow.chat) gets the same split through actions/npm-ci.
// Its own permissions block caps the token at contents: read + packages: read.
const workflowsDir = new URL('../.github/workflows/', import.meta.url);
const readWorkflow = (name) => readFileSync(fileURLToPath(new URL(name, workflowsDir)), 'utf8');
const ci = readWorkflow('reusable-ci.yml');

function job(text, name) {
  const m = text.match(new RegExp(`^  ${name}:\\n([\\s\\S]*?)(?=^  \\S|(?![\\s\\S]))`, 'm'));
  assert.ok(m, `job "${name}" exists`);
  return m[1];
}

function jobSteps(jobText) {
  return jobText
    .slice(jobText.indexOf('\n    steps:\n'))
    .split(/\n(?= {6}- )/)
    .slice(1)
    .map((text) => ({ name: (text.match(/^ {6}- name:\s*(.+)$/m) ?? [])[1]?.trim(), text }));
}

const tokenRef = /\$\{\{\s*(secrets\.GITHUB_TOKEN|github\.token)\s*\}\}/;
const scoped = (t) =>
  /^\s*registry-url:\s*['"]?https:\/\/npm\.pkg\.github\.com\/?['"]?\s*$/m.test(t) &&
  /^\s*scope:\s*['"]?@tonywritescode['"]?\s*$/m.test(t);

test('reusable-ci.yml: permissions exactly contents: read, packages: read; no secrets', () => {
  const block = ci.match(/^permissions:\n((?:  .*\n)+)\njobs:\n/m);
  assert.ok(block, 'workflow-level permissions block just before jobs:');
  assert.deepEqual(block[1].trim().split('\n').map((l) => l.trim()), ['contents: read', 'packages: read']);
  assert.doesNotMatch(ci, /^ {4}permissions:/m, 'no job widens permissions');
  assert.doesNotMatch(ci, /^ {4}secrets:/m);
  assert.doesNotMatch(ci, /secrets\.(?!GITHUB_TOKEN\b)[A-Za-z_]/);
});

for (const name of ['quality', 'test']) {
  test(`reusable-ci.yml ${name}: npm ci --ignore-scripts with the token, then npm rebuild without it`, () => {
    const st = jobSteps(job(ci, name));
    const setup = st.find((s) => /uses: actions\/setup-node@/.test(s.text));
    assert.ok(setup && scoped(setup.text), 'setup-node sends only @tonywritescode to GitHub Packages');

    const i = st.findIndex((s) => s.name === 'Install dependencies');
    assert.notEqual(i, -1, '"Install dependencies" exists');
    const install = st[i].text;
    assert.match(install, /uses: tonywritescode\/\.github\/actions\/npm-ci@[0-9a-f]{40}/);
    assert.match(install, /^\s*mode:\s*install\s*$/m);
    assert.match(install, /^\s*args:\s*--ignore-scripts\s*$/m);
    assert.match(install, new RegExp(`^\\s*NODE_AUTH_TOKEN:\\s*${tokenRef.source}\\s*$`, 'm'));

    assert.equal(st[i + 1]?.name, 'Run install scripts', '"Run install scripts" follows');
    const rebuild = st[i + 1].text;
    assert.match(rebuild, /^\s*run:\s*npm rebuild && npm run prepare --if-present\s*$/m);
    assert.doesNotMatch(rebuild, /NODE_AUTH_TOKEN|GITHUB_TOKEN|github\.token|secrets\.|ignore-scripts/i);

    const holders = st.filter((s) => /NODE_AUTH_TOKEN/.test(s.text)).map((s) => s.name);
    assert.deepEqual(holders, ['Install dependencies'], 'only the install step has the token');
  });
}

test('reusable-ci.yml client: the client install gets no NODE_AUTH_TOKEN', () => {
  const text = job(ci, 'client');
  assert.match(text, /^\s*directory:\s*client\s*$/m, 'client install exists');
  assert.doesNotMatch(text, /NODE_AUTH_TOKEN|GITHUB_TOKEN|github\.token|secrets\./);
  assert.ok(!scoped(text) && !/registry-url/.test(text), 'client does not use GitHub Packages');
});

test('reusable-ci.yml: the token appears only on the two root installs, never printed or written', () => {
  assert.equal((ci.match(new RegExp(tokenRef.source, 'g')) ?? []).length, 2);
  assert.doesNotMatch(ci, /(echo|printf|cat|tee)[^\n]*(NODE_AUTH_TOKEN|_authToken)/);
  assert.doesNotMatch(ci, /(NODE_AUTH_TOKEN|_authToken)[^\n]*>/);
  assert.doesNotMatch(ci, /GITHUB_(ENV|OUTPUT|STATE)[^\n]*TOKEN|TOKEN[^\n]*GITHUB_(ENV|OUTPUT|STATE)/);
  assert.doesNotMatch(ci, /npm\s+config\s+set|\.npmrc/);
});

const reusable = readdirSync(fileURLToPath(workflowsDir)).filter((f) => /^reusable-.*\.ya?ml$/.test(f));

test('every actions/checkout in the reusable workflows sets persist-credentials: false', () => {
  assert.ok(reusable.length >= 6, 'found the reusable workflows');
  let count = 0;
  for (const name of reusable) {
    const text = readWorkflow(name);
    for (const chunk of text.split(/\n(?=\s*- )/)) {
      if (!/uses:\s*actions\/checkout@/.test(chunk)) continue;
      count += 1;
      assert.match(chunk, /^\s*persist-credentials:\s*false\s*$/m, `${name}: checkout keeps the token out of .git/config`);
    }
  }
  assert.ok(count >= 8, `checked ${count} checkouts`);
});

test('reusable-python-ci.yml asks only for contents: read', () => {
  const py = readWorkflow('reusable-python-ci.yml');
  const block = py.match(/^permissions:\n((?:  .*\n)+)/m);
  assert.ok(block, 'top-level permissions block');
  assert.deepEqual(block[1].trim().split('\n').map((l) => l.trim()), ['contents: read']);
  assert.doesNotMatch(py, /^ {4}permissions:/m);
});
