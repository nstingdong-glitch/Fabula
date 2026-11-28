// Preloaded explicitly before the existing DSH CLI. No prompt, key or response logging.
import fs from 'node:fs';
const configPath = process.env.QQ_DSH_GUARD;
if (!configPath) throw new Error('Missing task guard config');
const config = JSON.parse(fs.readFileSync(configPath, 'utf8'));
const realFetch = globalThis.fetch;
if (typeof realFetch !== 'function') throw new Error('DSH fetch unavailable');
const statePath = configPath + '.meter.json';
const lockPath = configPath + '.lock';
function reserve(input, output) {
  // Cross-process fail-closed lock: inherited child Agents share the same task cap.
  const lock = fs.openSync(lockPath, 'wx');
  try {
    const state = fs.existsSync(statePath) ? JSON.parse(fs.readFileSync(statePath, 'utf8')) : {requests: 0, tokens: 0, cost_micro: 0};
    const tokenRoom = config.max_tokens - state.tokens - input;
    const costRoom = Math.floor((config.max_cost_micro - state.cost_micro - Math.ceil(input * config.input_price * config.factor)) / (config.output_price * config.factor));
    output = Math.min(output, tokenRoom, costRoom);
    if (state.requests >= config.max_requests || output < 1) throw new Error('DSH_TASK_BUDGET_EXHAUSTED');
    state.requests += 1;
    state.tokens += input + output;
    state.cost_micro += Math.ceil((input * config.input_price + output * config.output_price) * config.factor);
    fs.writeFileSync(statePath + '.tmp', JSON.stringify(state), {mode: 0o600});
    fs.renameSync(statePath + '.tmp', statePath);
    return output;
  } finally {
    fs.closeSync(lock);
    fs.unlinkSync(lockPath);
  }
}
globalThis.fetch = async (resource, init = {}) => {
  const url = new URL(typeof resource === 'string' || resource instanceof URL ? resource : resource.url);
  const modelPath = /\/(messages|chat\/completions)\/?$/.test(url.pathname);
  if (modelPath) {
    if (url.origin !== 'https://api.deepseek.com' || !['/anthropic/v1/messages', '/v1/messages', '/chat/completions', '/v1/chat/completions'].includes(url.pathname)) {
      throw new Error('DSH_TASK_UNMETERED_PROVIDER_BLOCKED');
    }
    if (typeof init.body !== 'string') throw new Error('DSH_TASK_UNMETERED_BODY_BLOCKED');
    const body = JSON.parse(init.body);
    // Only text tasks. Remote image/file handles need separate pricing and are refused.
    if (/"type"\s*:\s*"(?:image|document)"/.test(init.body)) throw new Error('DSH_TASK_MEDIA_PRICING_UNAVAILABLE');
    const input = Buffer.byteLength(init.body, 'utf8') + 4096;
    const requested = body.max_tokens;
    if (!Number.isSafeInteger(requested) || requested <= 0) throw new Error('DSH_TASK_OUTPUT_LIMIT_REQUIRED');
    body.max_tokens = reserve(input, requested);
    // Full reservation stays charged locally even on transport error. Never silently retry for free.
    return realFetch(resource, {...init, body: JSON.stringify(body), redirect: 'error'});
  }
  return realFetch(resource, init);
};
fs.writeFileSync(configPath + '.loaded', 'guard-v1', {mode: 0o600});
