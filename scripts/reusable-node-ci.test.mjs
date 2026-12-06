// Guards reusable-node-ci.yml against the Actions dependency cache hanging
// self-hosted runners: the cache must run only on GitHub-hosted runners, the
// cache step must be time-capped, and the job must stay short.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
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

test('shared workflows default to vars.CI_RUNNER, falling back to ubuntu-latest', () => {
  for (const name of [
    'reusable-ci.yml',
    'reusable-node-ci.yml',
    'reusable-release.yml',
    'reusable-grok-pr-review.yml',
  ]) {
    const text = readFileSync(
      fileURLToPath(new URL(`../.github/workflows/${name}`, import.meta.url)),
      'utf8',
    );
    assert.ok(text.includes(`vars.CI_RUNNER || '"ubuntu-latest"'`), `${name} uses vars.CI_RUNNER`);
    assert.ok(!text.includes('RUNS_ON_POOL'), `${name} does not mention RUNS_ON_POOL`);
    assert.ok(!text.includes('"ARM64"'), `${name} does not mention "ARM64"`);
  }
});

// GitHub Packages: @tonywritescode/* installs with the job's own GITHUB_TOKEN.
// No PAT, no org secret, no secrets input; everything else stays on npmjs.

test('workflow permissions are exactly contents: read, actions: write, packages: read', () => {
  const block = yaml.match(/^permissions:\n((?:  .*\n)+)/m);
  assert.ok(block, 'workflow has a top-level permissions block');
  const perms = Object.fromEntries(
    block[1]
      .trim()
      .split('\n')
      .map((line) => line.trim().split(/:\s*/)),
  );
  assert.deepEqual(perms, { contents: 'read', actions: 'write', packages: 'read' });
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

test('install step gets NODE_AUTH_TOKEN from the job GITHUB_TOKEN', () => {
  assert.match(
    step('Install dependencies'),
    /^\s*NODE_AUTH_TOKEN:\s*\$\{\{\s*(secrets\.GITHUB_TOKEN|github\.token)\s*\}\}\s*$/m,
  );
});

test('only the install step carries the token, and nothing prints it', () => {
  const holders = steps().filter((s) => /NODE_AUTH_TOKEN:\s*\$\{\{/.test(s.text));
  assert.deepEqual(holders.map((s) => s.name), ['Install dependencies']);
  assert.doesNotMatch(yaml, /(echo|printf|cat)[^\n]*NODE_AUTH_TOKEN/);
  assert.doesNotMatch(yaml, /secrets\.(?!GITHUB_TOKEN\b)[A-Za-z_]/);
});

test('README tells node-ci callers to grant packages: read', () => {
  const readme = readFileSync(fileURLToPath(new URL('../README.md', import.meta.url)), 'utf8');
  const section = readme.slice(readme.indexOf('### Node CI'), readme.indexOf('### Python CI'));
  assert.match(section, /packages: read/);
  const example = readme.slice(readme.indexOf('### Example caller'));
  assert.match(example, /^permissions:\n  contents: read\n  actions: write\n  packages: read\n/m);
});

// reusable-ci.yml (getflow.chat) has no permissions block: it inherits the
// caller's token, so it only needs the scoped registry and the install token.
test('reusable-ci.yml installs @tonywritescode from GitHub Packages with the job token', () => {
  const ci = readFileSync(
    fileURLToPath(new URL('../.github/workflows/reusable-ci.yml', import.meta.url)),
    'utf8',
  );
  assert.doesNotMatch(ci, /^\s*permissions:/m, 'no permissions block (inherits the caller)');
  assert.doesNotMatch(ci, /^ {4}secrets:/m, 'workflow_call takes no secrets');
  assert.doesNotMatch(ci, /secrets\.(?!GITHUB_TOKEN\b)[A-Za-z_]/);

  const setups = ci
    .split(/\n(?=\s*- uses: actions\/setup-node@)/)
    .slice(1)
    .map((t) => t.split(/\n {6}- /)[0]);
  assert.equal(setups.length, 3, 'three setup-node steps');
  for (const s of setups) {
    assert.match(s, /^\s*registry-url:\s*['"]?https:\/\/npm\.pkg\.github\.com\/?['"]?\s*$/m);
    assert.match(s, /^\s*scope:\s*['"]?@tonywritescode['"]?\s*$/m);
  }

  const installs = ci
    .split(/\n(?=\s*- uses: tonywritescode\/\.github\/actions\/npm-ci@)/)
    .slice(1)
    .map((t) => t.split(/\n {6}- /)[0])
    .filter((t) => /mode:\s*install/.test(t));
  assert.equal(installs.length, 3, 'three npm-ci install steps');
  for (const s of installs) {
    assert.match(s, /^\s*NODE_AUTH_TOKEN:\s*\$\{\{\s*(secrets\.GITHUB_TOKEN|github\.token)\s*\}\}\s*$/m);
  }
  const holders = ci.match(/NODE_AUTH_TOKEN:\s*\$\{\{/g) ?? [];
  assert.equal(holders.length, 3, 'only the three install steps carry the token');
});
