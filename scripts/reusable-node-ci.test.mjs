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
