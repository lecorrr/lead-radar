// Runs the JavaScript of each Code node straight from n8n/workflows/*.json, with n8n's
// $input, $(), $execution and $getWorkflowStaticData replaced by test data, and checks the
// workflow files themselves. Run with: node --test n8n/tests
import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import { test } from 'node:test';

const DIR = new URL('../workflows/', import.meta.url);
const workflows = Object.fromEntries(
  readdirSync(DIR)
    .filter((name) => name.endsWith('.json'))
    .map((name) => [name.replace('.json', ''), JSON.parse(readFileSync(new URL(name, DIR), 'utf8'))]),
);
const main = workflows['lead-radar'];
const notify = workflows['lead-radar-notify'];
const errors = workflows['lead-radar-errors'];

function codeOf(workflow, name) {
  const node = workflow.nodes.find((candidate) => candidate.name === name);
  assert.ok(node, `no node named ${name}`);
  return node.parameters.jsCode;
}

function items(list) {
  return list.map((json) => ({ json }));
}

// Runs a Code node's code ("Run Once for All Items") the way n8n wraps it, synchronously.
function run(js, { input = [], nodes = {}, staticData = {}, executionId = '42' } = {}) {
  const $input = { first: () => ({ json: input[0] }), all: () => items(input) };
  const $ = (name) => {
    if (!(name in nodes)) throw new Error(`the code asked for node ${name}`);
    return { first: () => ({ json: nodes[name][0] }), all: () => items(nodes[name]) };
  };
  const body = new Function('$input', '$', '$execution', '$getWorkflowStaticData', `return (() => {\n${js}\n})();`);
  return body($input, $, { id: executionId }, () => staticData);
}

const CONFIG = {
  profile: 'automation-agency',
  area_relation_id: 421866,
  area_label: 'Київ',
  max_firms: 40,
  batch_size: 2,
  airtable_base_id: 'appABCDEFGHIJKLMN',
  airtable_table: 'Leads',
  digest_top: 2,
};
const TAGS = ['office=accountant', 'office=lawyer'];

function element(id, tags, type = 'node') {
  return { type, id, tags };
}

function lead(overrides = {}) {
  return {
    key: 'auditplus.com.ua',
    name: 'Аудит Плюс',
    status: 'qualified',
    reason: 'Document intake: manual entry',
    score: 85,
    priority: 'A',
    pitch_label: 'Document intake',
    pains: [{ text: 'manual entry', evidence: 'вносять їх у BAS вручну', page_url: 'https://auditplus.com.ua/' }],
    opener: 'Добрий день!',
    website: 'https://auditplus.com.ua/',
    email: 'info@auditplus.com.ua',
    phone: null,
    city: 'Київ',
    category_label: 'accounting or audit firm',
    source_url: 'https://www.openstreetmap.org/node/1',
    checked_at: '2026-12-05T09:00:00Z',
    ...overrides,
  };
}

// --- Overpass query ---------------------------------------------------------------------

test('the Overpass query looks for every profile tag with a website, in the area', () => {
  const [out] = run(codeOf(main, 'Overpass query'), {
    input: [{ osm: TAGS.map((tag) => ({ tag, label: tag })) }],
    nodes: { Config: [CONFIG] },
  });
  assert.match(out.json.query, /area\(id:3600421866\)->\.city;/);
  assert.match(out.json.query, /nwr\["office"="accountant"\]\["website"\]\(area\.city\);/);
  assert.match(out.json.query, /nwr\["office"="lawyer"\]\["contact:website"\]\(area\.city\);/);
  assert.match(out.json.query, /^\[out:json\]\[timeout:90\];/);
  assert.deepEqual(out.json.tags, TAGS);
});

test('the Overpass query refuses a bad area or bad tags', () => {
  const js = codeOf(main, 'Overpass query');
  assert.throws(() => run(js, { input: [{ osm: [{ tag: 'office=accountant' }] }], nodes: { Config: [{ ...CONFIG, area_relation_id: 'Kyiv' }] } }), /relation id/);
  assert.throws(() => run(js, { input: [{ osm: [{ tag: 'office"]; out;' }] }], nodes: { Config: [CONFIG] } }), /no usable map tags/);
});

// --- Firms to batches -------------------------------------------------------------------

function batches(elements, { config = CONFIG, staticData = {} } = {}) {
  return run(codeOf(main, 'Firms to batches'), {
    input: [{ elements }],
    nodes: { Config: [config], 'Overpass query': [{ tags: TAGS }] },
    staticData,
  });
}

test('map elements become candidates in the service shape', () => {
  const out = batches([
    element(2, { name: 'Аудит Плюс', office: 'accountant', website: 'auditplus.com.ua; https://old.ua', phone: '+380441234567', 'addr:street': 'Хрещатик', 'addr:housenumber': '10' }),
    element(1, { 'name:uk': 'ЮК Лекс', office: 'lawyer', 'contact:website': 'https://lex.ua', brand: 'Лекс', 'addr:city': 'Бровари' }, 'way'),
  ]);
  const [firstFirm, secondFirm] = out[0].json.candidates;
  assert.deepEqual(firstFirm, {
    source: 'osm', source_id: 'node/2', name: 'Аудит Плюс', category: 'office=accountant',
    website: 'auditplus.com.ua', phone: '+380441234567', email: null, address: 'Хрещатик, 10',
    city: 'Київ', brand: null, source_url: 'https://www.openstreetmap.org/node/2',
  });
  assert.equal(secondFirm.source_id, 'way/1');
  assert.equal(secondFirm.city, 'Бровари');
  assert.equal(secondFirm.brand, 'Лекс');
  assert.equal(out[0].json.run_id, 'n8n-42');
  assert.equal(out[0].json.profile, 'automation-agency');
});

test('elements without a name, a website or a profile category are left out, duplicates once', () => {
  const out = batches([
    element(1, { office: 'accountant', website: 'a.ua' }),
    element(2, { name: 'B', office: 'accountant' }),
    element(3, { name: 'C', office: 'dentist', website: 'c.ua' }),
    element(4, { name: 'D', office: 'accountant', website: 'd.ua' }),
    element(4, { name: 'D', office: 'accountant', website: 'd.ua' }),
  ]);
  assert.deepEqual(out.flatMap((item) => item.json.candidates).map((c) => c.source_id), ['node/4']);
});

test('firms go out in batches of batch_size, the next max_firms each run', () => {
  const elements = [1, 2, 3, 4, 5].map((id) => element(id, { name: `F${id}`, office: 'accountant', website: `f${id}.ua` }));
  const staticData = {};
  const config = { ...CONFIG, max_firms: 3, batch_size: 2 };
  const ids = (out) => out.flatMap((item) => item.json.candidates.map((c) => c.source_id));
  const first = batches(elements, { config, staticData });
  assert.deepEqual(first.map((item) => item.json.candidates.length), [2, 1]);
  assert.deepEqual(ids(first), ['node/1', 'node/2', 'node/3']);
  assert.deepEqual(ids(batches(elements, { config, staticData })), ['node/4', 'node/5', 'node/1']);
});

test('no firms still gives one empty batch, and bad settings fail', () => {
  const out = batches([]);
  assert.equal(out.length, 1);
  assert.deepEqual(out[0].json.candidates, []);
  assert.throws(() => batches([], { config: { ...CONFIG, batch_size: 30 } }), /batch_size/);
  assert.throws(() => batches([], { config: { ...CONFIG, max_firms: 0 } }), /max_firms/);
  assert.throws(
    () => run(codeOf(main, 'Firms to batches'), { input: [{ remark: 'runtime error' }], nodes: { Config: [CONFIG], 'Overpass query': [{ tags: TAGS }] } }),
    /without an elements list/,
  );
});

// --- Leads to Airtable records ----------------------------------------------------------

test('qualified leads become Airtable records, ten per item, without empty fields', () => {
  const results = [...Array(12).keys()].map((i) => lead({ key: `f${i}.ua` }));
  results.push(lead({ key: 'x.ua', status: 'rejected' }));
  const out = run(codeOf(main, 'Leads to Airtable records'), {
    input: [{ results: results.slice(0, 7) }, { results: results.slice(7) }],
    nodes: { Config: [CONFIG] },
  });
  assert.deepEqual(out.map((item) => item.json.records.length), [10, 2]);
  const { fields } = out[0].json.records[0];
  assert.equal(fields['Lead key'], 'f0.ua');
  assert.equal(fields.Why, '• manual entry\n  «вносять їх у BAS вручну» (https://auditplus.com.ua/)');
  assert.equal(fields.Checked, '2026-12-05');
  assert.equal('Phone' in fields, false);
  assert.equal('Stage' in fields, false);
});

test('without leads there is one empty item; with leads a base id is required', () => {
  const js = codeOf(main, 'Leads to Airtable records');
  const none = run(js, { input: [{ results: [lead({ status: 'rejected' })] }], nodes: { Config: [{ ...CONFIG, airtable_base_id: '' }] } });
  assert.deepEqual(none.map((item) => item.json), [{ records: [] }]);
  assert.throws(() => run(js, { input: [{ results: [lead()] }], nodes: { Config: [{ ...CONFIG, airtable_base_id: '' }] } }), /airtable_base_id/);
});

// --- Digest -----------------------------------------------------------------------------

function digest(results, airtableAnswers) {
  const [out] = run(codeOf(main, 'Digest'), {
    input: airtableAnswers,
    nodes: { Config: [CONFIG], 'Qualify (lead-radar)': [{ results }] },
  });
  return out.json.text;
}

test('the digest counts, sums Airtable answers and lists the best leads, escaped', () => {
  const text = digest(
    [
      lead({ name: 'B & <Co>', score: 72, priority: 'B' }),
      lead({ name: 'Top', score: 91, priority: 'A' }),
      lead({ name: 'Third', score: 65, priority: 'C' }),
      { status: 'rejected', reason: 'score 40 is below 60' },
      { status: 'skipped', reason: 'the model did not answer: timeout' },
    ],
    [{ records: [], createdRecords: ['rec1', 'rec2'], updatedRecords: ['rec3'] }],
  );
  assert.match(text, /Checked 5 firms: 3 qualified \(A 1 · B 1 · C 1\), 1 rejected, 1 skipped\./);
  assert.match(text, /Airtable: 2 new, 1 updated\./);
  assert.match(text, /1\. Top \(A, 91\)/);
  assert.match(text, /2\. B &amp; &lt;Co&gt; \(B, 72\)/);
  assert.doesNotMatch(text, /Third/);
  assert.match(text, /1 firm\(s\) could not be assessed/);
});

test('the digest counts the websites that did not answer among the rejected', () => {
  const unreachable = (reason) => ({ status: 'rejected', reason, site_error: 'unreachable' });
  const text = digest(
    [unreachable('website unreachable: a'), unreachable('website unreachable: b'), { status: 'rejected', reason: 'score 40 is below 60' }],
    [{ records: [] }],
  );
  assert.match(text, /3 rejected \(2 sites did not answer\), 0 skipped\./);
  assert.match(digest([unreachable('website unreachable: a')], [{ records: [] }]), /1 rejected \(1 site did not answer\)/);
});

test('the digest says when no firm was found', () => {
  assert.match(digest([], [{ records: [] }]), /No firms with a website were found/);
});

// --- notify and errors ------------------------------------------------------------------

test('notify sends nothing without a chat id and cuts long texts', () => {
  const js = codeOf(notify, 'Message');
  assert.deepEqual(run(js, { nodes: { Config: [{ telegram_chat_id: ' ' }], 'When called': [{ text: 'x' }] } }), []);
  const [out] = run(js, { nodes: { Config: [{ telegram_chat_id: '-100123' }], 'When called': [{ text: 'я'.repeat(5000) }] } });
  assert.equal(out.json.chat_id, '-100123');
  assert.equal(out.json.text.length, 4000);
});

test('an alert names the workflow, the node and the error, for node and trigger failures', () => {
  const js = codeOf(errors, 'Alert');
  const [nodeFailure] = run(js, {
    input: [{ workflow: { name: 'Lead radar' }, execution: { lastNodeExecuted: 'Qualify (lead-radar)', error: { message: 'HTTP 500 <oops>' }, url: 'http://n8n/e/1' } }],
  });
  assert.match(nodeFailure.json.text, /Node: Qualify \(lead-radar\)\nError: HTTP 500 &lt;oops&gt;\nExecution: http:\/\/n8n\/e\/1/);
  const [triggerFailure] = run(js, { input: [{ workflow: { name: 'Lead radar' }, trigger: { error: { message: 'schedule broke' } } }] });
  assert.match(triggerFailure.json.text, /Error: schedule broke/);
});

// --- the workflow files -----------------------------------------------------------------

test('every connection joins nodes that exist, and node names are unique', () => {
  for (const [file, workflow] of Object.entries(workflows)) {
    const names = workflow.nodes.map((node) => node.name);
    assert.equal(new Set(names).size, names.length, file);
    for (const [source, { main: outputs }] of Object.entries(workflow.connections)) {
      assert.ok(names.includes(source), `${file}: ${source}`);
      for (const link of outputs.flat()) assert.ok(names.includes(link.node), `${file}: ${link.node}`);
    }
  }
});

test('every Code node compiles and every $() names a node of its workflow', () => {
  for (const [file, workflow] of Object.entries(workflows)) {
    const names = new Set(workflow.nodes.map((node) => node.name));
    for (const node of workflow.nodes) {
      const text = JSON.stringify(node.parameters);
      for (const [, referenced] of text.matchAll(/\$\(\\?'([^'\\]+)\\?'\)/g)) {
        assert.ok(names.has(referenced), `${file} / ${node.name} refers to ${referenced}`);
      }
      if (node.type === 'n8n-nodes-base.code') {
        assert.doesNotThrow(() => new Function('$input', '$', '$execution', '$getWorkflowStaticData', `return (() => {\n${node.parameters.jsCode}\n})`), `${file} / ${node.name}`);
      }
    }
  }
});

test('failures go to the error workflow, and both senders call the notify workflow', () => {
  assert.equal(main.settings.errorWorkflow, errors.id);
  const callers = [...main.nodes, ...errors.nodes].filter((node) => node.type === 'n8n-nodes-base.executeWorkflow');
  assert.equal(callers.length, 2);
  for (const caller of callers) assert.equal(caller.parameters.workflowId.value, notify.id);
  assert.equal(notify.settings.errorWorkflow, undefined, 'a failing notify must not call the error workflow that calls it');
});

test('HTTP nodes that call other systems retry and have timeouts', () => {
  for (const node of main.nodes.filter((candidate) => candidate.type === 'n8n-nodes-base.httpRequest')) {
    assert.equal(node.retryOnFail, true, node.name);
    assert.ok(node.parameters.options.timeout > 0, node.name);
  }
});
