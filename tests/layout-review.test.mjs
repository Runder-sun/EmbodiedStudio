import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

const skill = readFileSync(new URL('../skills/scene-generation/SKILL.md', import.meta.url), 'utf8');
const api = readFileSync(new URL('../skills/scene-generation/references/api.md', import.meta.url), 'utf8');

test('author and independent reviewer have actionable multi-room open-space instructions', () => {
  const author = skill.split('## Construction and repair')[1].split('## ')[0];
  const visualReview = skill.split('| Visual quality |')[1].split('\n')[0];
  for (const phrase of ['whole-home overhead', 'tightening one boundary', 'moving mechanisms']) {
    assert.ok(author.includes(phrase), phrase);
  }
  for (const phrase of ['current frozen revision', 'entrance views', 'between which boundaries',
    'remaining area', 'doorway', 'needs_changes']) {
    assert.ok(visualReview.includes(phrase), phrase);
  }
});

test('independent scoring review checks both legal positives and same-end-state negatives', () => {
  for (const phrase of ['reachable True', 'same terminal pose', 'legitimate boundary', 'Unknown']) {
    assert.ok(api.includes(phrase), phrase);
  }
  for (const phrase of ['instantaneous velocity', 'single-hop', 'always returns None']) {
    assert.ok(skill.includes(phrase), phrase);
  }
});
