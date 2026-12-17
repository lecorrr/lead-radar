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
function firm(id) {
  return {
    source: 'osm', source_id: `node/${id}`, name: `F${id}`, category: 'office=accountant',
    website: `f${id}.ua`, source_url: `https://www.openstreetmap.org/node/${id}`,
  };
}

// The service's answer to POST /api/v1/firms.
function found(candidates, dataTime = '2026-12-05T21:20:00Z') {
  return {
    profile: 'automation-agency', area_relation_id: 421866, area_name: 'Київ',
    map: { url: 'https://download.geofabrik.de/europe/ukraine-latest.osm.pbf', downloaded_at: '2026-12-06T10:00:00Z', data_time: dataTime },
    candidates,
  };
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

// --- Firms to batches -------------------------------------------------------------------

function batches(candidates, { config = CONFIG, staticData = {} } = {}) {
  return run(codeOf(main, 'Firms to batches'), {
    input: [found(candidates)],
    nodes: { Config: [config] },
    staticData,
  });
}

test('firms go out unchanged in batches of batch_size, the next max_firms each run', () => {
  const firms = [1, 2, 3, 4, 5].map(firm);
  const staticData = {};
  const config = { ...CONFIG, max_firms: 3, batch_size: 2 };
  const ids = (out) => out.flatMap((item) => item.json.candidates.map((c) => c.source_id));
  const first = batches(firms, { config, staticData });
  assert.deepEqual(first.map((item) => item.json.candidates.length), [2, 1]);
  assert.deepEqual(first[0].json.candidates[0], firm(1));
  assert.deepEqual(ids(first), ['node/1', 'node/2', 'node/3']);
  assert.equal(first[0].json.run_id, 'n8n-42');
  assert.equal(first[0].json.profile, 'automation-agency');
  assert.deepEqual(ids(batches(firms, { config, staticData })), ['node/4', 'node/5', 'node/1']);
});

test('no firms still gives one empty batch, and bad settings or answers fail', () => {
  const out = batches([]);
  assert.equal(out.length, 1);
  assert.deepEqual(out[0].json.candidates, []);
  assert.throws(() => batches([], { config: { ...CONFIG, batch_size: 30 } }), /batch_size/);
  assert.throws(() => batches([], { config: { ...CONFIG, max_firms: 0 } }), /max_firms/);
  assert.throws(
    () => run(codeOf(main, 'Firms to batches'), { input: [{ detail: 'relation 1 is not in the map file' }], nodes: { Config: [CONFIG] } }),
    /without a candidates list/,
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
  // Without a link or notes these two are cleared rather than left out, so old ones go.
  assert.equal(fields['Quote link'], null);
  assert.equal(fields.Notes, null);
});

test("the quote link is the first reason's, and the notes are the flags as sentences", () => {
  const link = 'https://auditplus.com.ua/#:~:text=%D0%B2%D0%BD%D0%BE%D1%81%D1%8F%D1%82%D1%8C';
  const out = run(codeOf(main, 'Leads to Airtable records'), {
    input: [{ results: [lead({
      pains: [
        { text: 'manual entry', evidence: 'вносять їх у BAS вручну', page_url: 'https://auditplus.com.ua/', link },
        { text: 'hiring', evidence: 'шукаємо бухгалтера з первинки', page_url: 'https://auditplus.com.ua/jobs', link: 'https://auditplus.com.ua/jobs#:~:text=x' },
      ],
      flags: ['grade B kept from the last check: the score 68 is within 5 points of that grade', 'the reasons held in 2 of 3 answers'],
    })] }],
    nodes: { Config: [CONFIG] },
  });
  const { fields } = out[0].json.records[0];
  assert.equal(fields['Quote link'], link);
  assert.equal(
    fields.Notes,
    'Grade B kept from the last check: the score 68 is within 5 points of that grade.\nThe reasons held in 2 of 3 answers.',
  );
});

test('a lead that no longer qualifies keeps its row, cleared, with the reason', () => {
  const out = run(codeOf(main, 'Leads to Airtable records'), {
    input: [{ results: [
      lead({ key: 'kept.ua' }),
      lead({ key: 'gone.ua', status: 'rejected', reason: 'not the kind of firm the profile is for', score: null, priority: null, dropped: true }),
      lead({ key: 'never.ua', status: 'rejected', dropped: false }),
    ] }],
    nodes: { Config: [CONFIG] },
  });
  const [kept, gone] = out[0].json.records;
  assert.equal(out[0].json.records.length, 2);
  assert.equal(kept.fields['Lead key'], 'kept.ua');
  assert.deepEqual(gone.fields, {
    'Lead key': 'gone.ua',
    'Company': 'Аудит Плюс',
    'Priority': null,
    'Score': null,
    'Pitch': null,
    'Opener': null,
    'Why': 'No longer qualifies (checked 2026-12-05): not the kind of firm the profile is for',
    'Quote link': null,
    'Notes': null,
    'Checked': '2026-12-05',
  });
});

test('without leads there is one empty item; with leads a base id is required', () => {
  const js = codeOf(main, 'Leads to Airtable records');
  const none = run(js, { input: [{ results: [lead({ status: 'rejected' })] }], nodes: { Config: [{ ...CONFIG, airtable_base_id: '' }] } });
  assert.deepEqual(none.map((item) => item.json), [{ records: [] }]);
  assert.throws(() => run(js, { input: [{ results: [lead()] }], nodes: { Config: [{ ...CONFIG, airtable_base_id: '' }] } }), /airtable_base_id/);
});

// --- Digest -----------------------------------------------------------------------------

function digest(results, airtableAnswers, { onMap = results.length, dataTime } = {}) {
  const [out] = run(codeOf(main, 'Digest'), {
    input: airtableAnswers,
    nodes: {
      Config: [CONFIG],
      'Find firms (lead-radar)': [found([...Array(onMap).keys()].map(firm), dataTime)],
      'Qualify (lead-radar)': [{ results }],
    },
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
  assert.match(text, /Checked 5 of 5 firms on the map \(map data of 2026-12-05\): 3 qualified \(A 1 · B 1 · C 1\), 1 rejected, 1 skipped\./);
  assert.match(text, /Airtable: 2 new, 1 updated\./);
  assert.match(text, /1\. Top \(A, 91\)/);
  assert.match(text, /2\. B &amp; &lt;Co&gt; \(B, 72\)/);
  assert.doesNotMatch(text, /Third/);
  assert.match(text, /1 firm\(s\) could not be assessed/);
});

test('the digest says how many rows were cleared, apart from the leads written', () => {
  const row = (id, key) => ({ id, fields: { 'Lead key': key } });
  const gone = (key) => ({ key, status: 'rejected', reason: 'score 40 is below 60', dropped: true });
  const alone = digest([gone('gone.ua')], [{ records: [row('rec1', 'gone.ua')], createdRecords: [], updatedRecords: ['rec1'] }]);
  assert.match(alone, /0 qualified \(A 0 · B 0 · C 0\), 1 rejected, 0 skipped\./);
  assert.match(alone, /Airtable: 0 new, 0 updated, 1 cleared \(no longer qualifies\)\./);
  assert.doesNotMatch(alone, /Best leads/);
  // Seen in a real run as "0 new, 18 updated; 2 no longer qualify", which reads like 20 rows.
  const mixed = digest(
    [lead({ key: 'new.ua' }), lead({ key: 'kept.ua' }), gone('gone.ua'), gone('also-gone.ua')],
    [{
      records: [row('rec1', 'new.ua'), row('rec2', 'kept.ua'), row('rec3', 'gone.ua'), row('rec4', 'also-gone.ua')],
      createdRecords: ['rec1'],
      updatedRecords: ['rec2', 'rec3', 'rec4'],
    }],
  );
  assert.match(mixed, /Airtable: 1 new, 1 updated, 2 cleared \(no longer qualify\)\./);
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

test('the digest says when no firm was found, and how many firms on the map a run took', () => {
  assert.match(digest([], [{ records: [] }]), /No firms with a website were found .*\(map data of 2026-12-05\)/);
  const some = digest([{ status: 'rejected', reason: 'score 40 is below 60' }], [{ records: [] }], { onMap: 37, dataTime: null });
  assert.match(some, /Checked 1 of 37 firms on the map \(map data of an unknown date\)/);
});

// --- learning after the run -------------------------------------------------------------

// Airtable's answer to a GET of the table: one page of rows, and an offset when more follow.
function page(rows, offset) {
  const records = rows.map(([key, stage], index) => ({
    id: `rec${index}`, createdTime: '2026-12-05T09:00:00.000Z',
    fields: { ...(key ? { 'Lead key': key } : {}), ...(stage ? { Stage: stage } : {}) },
  }));
  return offset ? { records, offset } : { records };
}

function learnRequest(pages) {
  const [out] = run(codeOf(main, 'Learn request'), {
    input: pages,
    nodes: { Config: [CONFIG], 'Firms to batches': [{ profile: 'automation-agency', run_id: 'n8n-42', candidates: [] }] },
  });
  return out.json;
}

test('the learn request carries the run and the stages of every Airtable page', () => {
  const body = learnRequest([
    page([['a.ua', 'Meeting'], ['b.ua', 'Not a fit']], 'itr1'),
    page([['c.ua', 'Meeting'], ['', 'Meeting'], ['d.ua', '']]),
  ]);
  assert.deepEqual(body, {
    profile: 'automation-agency',
    run_id: 'n8n-42',
    outcomes: [
      { key: 'a.ua', stage: 'Meeting' },
      { key: 'b.ua', stage: 'Not a fit' },
      { key: 'c.ua', stage: 'Meeting' },
    ],
  });
  assert.deepEqual(learnRequest([page([])]).outcomes, []);
});

test('when Airtable could not be read, no outcomes are sent and lead-radar keeps its own', () => {
  assert.equal(learnRequest([{ error: { message: 'The service was not able to process your request' } }]).outcomes, null);
  assert.equal(learnRequest([page([['a.ua', 'Meeting']], 'itr1'), { error: { message: 'timeout' } }]).outcomes, null);
  assert.equal(learnRequest([]).outcomes, null);
});

test("the learning note is lead-radar's text, or why learning did not run, escaped", () => {
  const js = codeOf(main, 'Learning note');
  const [sent] = run(js, { input: [{ text: '<b>Lead radar learning</b> · automation-agency\nLessons: no change.' }] });
  assert.equal(sent.json.text, '<b>Lead radar learning</b> · automation-agency\nLessons: no change.');
  const [failed] = run(js, { input: [{ error: { message: 'connect ECONNREFUSED <lead-radar>' } }] });
  assert.equal(failed.json.text, '<b>Lead radar learning</b> did not run: connect ECONNREFUSED &lt;lead-radar&gt;');
});

test('learning follows the digest, reads only the stages it needs, and cannot fail the run', () => {
  const next = (name) => main.connections[name].main[0].map((link) => link.node);
  assert.deepEqual(next('Send digest'), ['Outcomes from Airtable']);
  assert.deepEqual(next('Outcomes from Airtable'), ['Learn request']);
  assert.deepEqual(next('Learn request'), ['Learn (lead-radar)']);
  assert.deepEqual(next('Learn (lead-radar)'), ['Learning note']);
  assert.deepEqual(next('Learning note'), ['Send learning note']);
  const node = (name) => main.nodes.find((candidate) => candidate.name === name);
  // notify returns nothing while no chat id is set; the learning step must still run
  assert.equal(node('Send digest').alwaysOutputData, true);
  const outcomes = node('Outcomes from Airtable');
  assert.equal(outcomes.parameters.method ?? 'GET', 'GET');
  assert.equal(outcomes.executeOnce, true);
  assert.match(outcomes.parameters.url, /filterByFormula=\{\{ encodeURIComponent\("OR\(\{Stage\}='Meeting',\{Stage\}='Not a fit'\)"\) \}\}$/);
  assert.match(outcomes.parameters.url, /fields%5B%5D=Lead%20key&fields%5B%5D=Stage/);
  assert.equal(outcomes.parameters.options.pagination.pagination.parameters.parameters[0].name, 'offset');
  const learn = node('Learn (lead-radar)');
  assert.match(learn.parameters.url, /\/api\/v1\/learn$/);
  assert.ok(learn.parameters.options.timeout >= 20 * 60 * 1000);
  for (const name of ['Outcomes from Airtable', 'Learn (lead-radar)']) {
    assert.equal(node(name).onError, 'continueRegularOutput', name);
  }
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

test('failures go to the error workflow, and the three senders call the notify workflow', () => {
  assert.equal(main.settings.errorWorkflow, errors.id);
  const callers = [...main.nodes, ...errors.nodes].filter((node) => node.type === 'n8n-nodes-base.executeWorkflow');
  assert.equal(callers.length, 3);
  for (const caller of callers) assert.equal(caller.parameters.workflowId.value, notify.id);
  assert.equal(notify.settings.errorWorkflow, undefined, 'a failing notify must not call the error workflow that calls it');
});

test('firms come from lead-radar with the profile and area of Config, and no node calls a map server', () => {
  const find = main.nodes.find((node) => node.name === 'Find firms (lead-radar)');
  assert.equal(find.parameters.method, 'POST');
  assert.match(find.parameters.url, /^=\{\{ \$json\.lead_radar_url \}\}\/api\/v1\/firms$/);
  for (const field of ['profile', 'area_relation_id', 'area_label']) {
    assert.match(find.parameters.jsonBody, new RegExp(`${field}: \\$json\\.${field}`), field);
  }
  // the first search downloads the map file, so it may take minutes
  assert.ok(find.parameters.options.timeout >= 10 * 60 * 1000);
  const config = main.nodes.find((node) => node.name === 'Config').parameters.assignments.assignments;
  assert.deepEqual(config.filter((field) => /overpass/i.test(field.name)), []);
  for (const node of main.nodes.filter((candidate) => candidate.type === 'n8n-nodes-base.httpRequest')) {
    assert.doesNotMatch(JSON.stringify(node.parameters), /overpass/i, node.name);
  }
});

test('HTTP nodes that call other systems retry and have timeouts', () => {
  for (const node of main.nodes.filter((candidate) => candidate.type === 'n8n-nodes-base.httpRequest')) {
    assert.equal(node.retryOnFail, true, node.name);
    assert.ok(node.parameters.options.timeout > 0, node.name);
  }
});
