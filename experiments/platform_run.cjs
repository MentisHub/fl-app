'use strict';

// Runs inside platform-backend: credentials remain in that container, never in the coordinator.
const fs = require('node:fs');
const { createRequire } = require('node:module');
const backend = createRequire('/usr/src/app/apps/backend/package.json');
const { Client } = backend('pg');
const { createClient } = backend('@supabase/supabase-js');
const { ControlClient } = backend('@platform/proto');
const { credentials, Metadata } = backend('@grpc/grpc-js');
const Docker = backend('dockerode');

const PROJECT = '2fc4fe4c-23bd-422b-8adc-c54ce5192d02';
const UUID = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/;
const DECIMAL = /^[1-9][0-9]{0,19}$/;
const FILE = /^\/tmp\/tcc_[a-z0-9_-]+\.json$/;
const action = process.argv[2];
const inputPath = process.argv[3];
const outputPath = process.argv[4];
if (!['launch', 'export', 'status'].includes(action) || !FILE.test(inputPath) ||
    (action !== 'status' && !FILE.test(outputPath))) throw new Error('invalid action or artifact path');
if (action !== 'status' && fs.existsSync(outputPath)) throw new Error('output already exists');
const input = JSON.parse(fs.readFileSync(inputPath, 'utf8'));
const db = new Client({ connectionString: process.env.SERVICE_DATABASE_URL });
const auth = createClient(process.env.SUPABASE_URL, process.env.SUPABASE_SERVICE_KEY,
  { auth: { persistSession: false, autoRefreshToken: false } });
let authenticated = false;

function save(path, value) {
  fs.writeFileSync(path, JSON.stringify(value, null, 2) + '\n', { flag: 'wx', mode: 0o600 });
}

async function session() {
  const owner = (await db.query(`select u.email, pm.role from platform.projects p
    join platform.organizations o on o.id=p.organization_id
    join platform.users u on u.id=o.owner_id
    left join platform.project_members pm on pm.project_id=p.id and pm.user_id=u.id
    where p.id=$1`, [PROJECT])).rows[0];
  if (!owner?.email || owner.role !== 'ADMIN') throw new Error('project admin unavailable');
  const link = await auth.auth.admin.generateLink({ type: 'magiclink', email: owner.email });
  if (link.error || !link.data?.properties?.email_otp) throw new Error('admin session issuance failed');
  const verified = await auth.auth.verifyOtp({
    type: 'magiclink', email: owner.email, token: link.data.properties.email_otp,
  });
  if (verified.error || !verified.data?.session?.access_token) throw new Error('admin session failed');
  authenticated = true;
  return verified.data.session.access_token;
}

async function request(url, token, method = 'GET', body) {
  const response = await fetch(`http://127.0.0.1:3000/v1/projects/${PROJECT}${url}`, {
    method, headers: { Authorization: `Bearer ${token}`,
      ...(body ? { 'content-type': 'application/json' } : {}) },
    body: body ? JSON.stringify(body) : undefined, signal: AbortSignal.timeout(300000),
  });
  if (!response.ok) throw new Error(`platform API returned HTTP ${response.status}`);
  return response.json();
}

function flowerStatus(runId) {
  const client = new ControlClient(`${process.env.SUPERLINK_HOST}:9093`, credentials.createSsl(
    fs.readFileSync(process.env.BACKEND_CA_PATH),
    fs.readFileSync(process.env.BACKEND_KEY_PATH),
    fs.readFileSync(process.env.BACKEND_CERT_PATH),
  ));
  return new Promise((resolve, reject) => {
    client.listRuns({ runId }, new Metadata(), (error, response) => {
      client.close();
      if (error) return reject(new Error(`Flower status RPC failed: ${error.code}`));
      const status = response?.runDict[runId]?.status;
      if (!status) return reject(new Error('Flower run status unavailable'));
      resolve({ status: status.status, sub_status: status.subStatus });
    });
  });
}

function validateDependencies(data, worker = false) {
  const keys = ['cuda', 'cuda_available', 'packages', 'torch', 'torchvision'];
  const packages = ['flwr', 'flwr-datasets', 'opentelemetry-api',
    'opentelemetry-exporter-otlp-proto-http', 'opentelemetry-sdk'].sort();
  if (!data || typeof data !== 'object' || Array.isArray(data) ||
      JSON.stringify(Object.keys(data).sort()) !== JSON.stringify(keys) ||
      !data.packages || typeof data.packages !== 'object' || Array.isArray(data.packages) ||
      JSON.stringify(Object.keys(data.packages).sort()) !== JSON.stringify(packages) ||
      typeof data.cuda_available !== 'boolean' ||
      !['2.11.0', '2.11.0+cpu', '2.11.0+cu128'].includes(data.torch) ||
      !['0.26.0', '0.26.0+cpu', '0.26.0+cu128'].includes(data.torchvision) ||
      ![null, '12.8'].includes(data.cuda) ||
      (data.cuda === '12.8' && (
        data.torch !== '2.11.0+cu128' || data.torchvision !== '0.26.0+cu128')) ||
      (data.cuda === null && (
        data.torch.endsWith('+cu128') || data.torchvision.endsWith('+cu128') ||
        data.cuda_available)) ||
      (worker && data.cuda === '12.8' && !data.cuda_available) ||
      Object.values(data.packages).some(version =>
        typeof version !== 'string' || !/^[0-9][0-9A-Za-z.+_-]{0,63}$/.test(version))) {
    throw new Error('invalid preinstalled dependency readiness');
  }
}

async function launch() {
  const manifest = input;
  const fab = manifest.fab;
  const experiment = manifest.experiment;
  const nodes = Object.values(manifest.node_evidence || {});
  if (!UUID.test(fab?.id || '') || !/^[0-9a-f]{64}$/.test(fab.hash) ||
      !['C0', 'C1', 'C2', 'C3'].includes(experiment?.condition) ||
      !['normal', 'label_corruption', 'client_delay', 'client_failure'].includes(experiment?.run_config?.['experiment-scenario']) ||
      nodes.length !== 3 || nodes.some(node => node.supernode?.status !== 'running' ||
        node.supernode?.image_id !== node.declared_images?.[manifest.images?.selected_role]) ||
      experiment.condition !== experiment.run_config['experiment-condition'] ||
      experiment.seed !== experiment.run_config['experiment-seed']) {
    throw new Error('run manifest does not match the three deployed SuperNodes');
  }
  const role = ['C0', 'C2'].includes(experiment.condition) ? 'native' : 'observability';
  const serverapp = manifest.images?.serverapp;
  const configuredRef = role === 'native' ? process.env.FL_APP_NATIVE_IMAGE : process.env.FL_APP_IMAGE;
  if (manifest.images?.selected_role !== role ||
      !/^sha256:[0-9a-f]{64}$/.test(serverapp?.image_id || '') ||
      serverapp.configured_ref !== configuredRef) {
    throw new Error('ServerApp image is not pinned to the selected condition');
  }
  if (serverapp.runtime_dependency_installation !== false ||
      nodes.some(node => node.runtime_dependency_installation !== false)) {
    throw new Error('sealed study requires runtime dependency installation disabled');
  }
  validateDependencies(serverapp.preinstalled_dependencies);
  for (const node of nodes) validateDependencies(node.preinstalled_dependencies, true);
  const row = (await db.query(`select fab_hash,project_id from platform.fabs where id=$1`, [fab.id])).rows[0];
  if (row?.fab_hash !== fab.hash.slice(0, 8) || row.project_id !== PROJECT) {
    throw new Error('manifest FAB does not match the project upload');
  }
  const state = (await db.query(`select
    (select count(*)::int from platform.training_runs where project_id=$1 and status='RUNNING') active,
    (select count(*)::int from platform.nodes where project_id=$1 and status='READY' and flower_node_id is not null) ready`, [PROJECT])).rows[0];
  if (state.active !== 0 || state.ready !== 3) throw new Error('Flower participants are not idle and ready');
  const manifestNodeIds = nodes.map(node => node.telemetry?.flower_node_id);
  if (new Set(manifestNodeIds).size !== 3 || manifestNodeIds.some(id =>
    typeof id !== 'string' || !DECIMAL.test(id) || BigInt(id) >= (1n << 64n))) {
    throw new Error('manifest lacks three distinct Flower participant IDs');
  }
  const registered = (await db.query(`select flower_node_id from platform.nodes
    where project_id=$1 and status='READY' and flower_node_id is not null`, [PROJECT])).rows;
  if (registered.length !== 3 || registered.some(node => !manifestNodeIds.includes(node.flower_node_id))) {
    throw new Error('manifest Flower participant IDs do not match current registrations');
  }
  const docker = new Docker({ socketPath: process.env.DOCKER_SOCKET });
  const runningContainers = await docker.listContainers({ all: false });
  if (runningContainers.some(container =>
    container.Names?.some(name => /^\/serverapp-[0-9a-f]{8}$/.test(name)))) {
    throw new Error('sealed serial study requires all previous ServerApp executors stopped');
  }
  const token = await session();
  let result = { stage: 'not-started', pilot: true };
  try {
    const created = await request('/trainings', token, 'POST', {
      fabId: fab.id, configuration: experiment.run_config,
    });
    if (!UUID.test(created.trainingRunId || '')) throw new Error('invalid training creation response');
    result = { stage: 'created', pilot: true, training_run_id: created.trainingRunId };
    await request(`/trainings/${created.trainingRunId}/deploy`, token, 'POST');
    result.stage = 'deployed';
    const deployed = await docker.getContainer(`serverapp-${created.trainingRunId.slice(0, 8)}`).inspect();
    if (deployed.Image !== serverapp.image_id) {
      throw new Error('deployed ServerApp image does not match preflight manifest');
    }
    const runtimeEnabled = deployed.Config.Cmd?.includes('--allow-runtime-dependency-installation') ?? false;
    if (runtimeEnabled !== serverapp.runtime_dependency_installation) {
      throw new Error('deployed ServerApp dependency policy does not match manifest');
    }
    await request(`/trainings/${created.trainingRunId}/run`, token, 'POST');
    const run = (await db.query(`select t.flower_run_id,t.started_at,t.status,
      n.metadata->>'containerName' serverapp_container from platform.training_runs t
      left join platform.nodes n on n.id=t.serverapp_id where t.id=$1`,
    [created.trainingRunId])).rows[0];
    if (run?.status !== 'RUNNING' || !DECIMAL.test(run.flower_run_id || '')) {
      throw new Error('Flower run did not enter RUNNING');
    }
    result = { stage: 'started', pilot: true, training_run_id: created.trainingRunId,
      flower_run_id: run.flower_run_id, started_at: run.started_at?.toISOString(),
      serverapp_container: run.serverapp_container };
    save(outputPath, result);
    console.log(`started training_run_id=${result.training_run_id} flower_run_id=${result.flower_run_id}`);
  } catch (error) {
    save(outputPath, result);
    throw error;
  }
}

async function archive() {
  const run = input;
  if (!UUID.test(run.training_run_id || '') || !DECIMAL.test(run.flower_run_id || '')) {
    throw new Error('invalid training run artifact');
  }
  const row = (await db.query(`select project_id,status,flower_run_id from platform.training_runs where id=$1`,
    [run.training_run_id])).rows[0];
  if (row?.project_id !== PROJECT || row.flower_run_id !== run.flower_run_id ||
      !['COMPLETED', 'FAILED', 'CANCELLED'].includes(row.status)) {
    throw new Error('training run is not terminal or does not match project');
  }
  const actual = await flowerStatus(run.flower_run_id);
  if (actual.status !== 'finished') throw new Error('Flower run is not terminal');
  const token = await session();
  const events = [];
  let after = '';
  for (let page = 0; page < 100; page++) {
    const suffix = after ? `&after=${encodeURIComponent(after)}` : '';
    const batch = await request(`/trainings/${run.training_run_id}/events?limit=200${suffix}`, token);
    if (!Array.isArray(batch)) throw new Error('invalid event page');
    events.push(...batch);
    if (batch.length < 200) break;
    const next = batch.at(-1).taskEventId;
    if (!DECIMAL.test(next || '') || next === after) throw new Error('event cursor did not advance');
    after = next;
    if (page === 99) throw new Error('event export exceeded pagination bound');
  }
  const metrics = await request(`/runs/${run.training_run_id}/metrics?step=5s`, token);
  if (!Array.isArray(metrics.series)) throw new Error('invalid metrics response');
  save(outputPath.replace(/\.json$/, '_events.json'), events);
  save(outputPath.replace(/\.json$/, '_metrics.json'), metrics);
  save(outputPath, { training_run_id: run.training_run_id, flower_run_id: run.flower_run_id,
    platform_status: row.status, flower_status: actual,
    event_count: events.length, metric_series_count: metrics.series.length });
  console.log(`archived events=${events.length} metric_series=${metrics.series.length} flower=${actual.sub_status}`);
}

async function main() {
  await db.connect();
  try {
    if (action === 'launch') await launch();
    if (action === 'export') await archive();
    if (action === 'status') {
      if (!DECIMAL.test(input.flower_run_id || '')) throw new Error('invalid Flower run ID');
      const status = await flowerStatus(input.flower_run_id);
      console.log(`flower_status=${status.status} sub_status=${status.sub_status}`);
    }
  } finally {
    if (authenticated) await auth.auth.signOut({ scope: 'local' });
    await db.end();
  }
}
main().catch(error => { console.error(`pipeline API ${action} failed: ${error.message}`); process.exitCode = 1; });
