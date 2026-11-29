function afterWeightReadyPaint() {
  return new Promise((resolve) => {
    const afterFrame =
      typeof requestAnimationFrame === 'function' ? requestAnimationFrame : (callback) => setTimeout(callback, 0);
    afterFrame(() => setTimeout(resolve, 0));
  });
}

const failure = (error) => ({ error: error instanceof Error ? error.message : String(error) });
const succeeded = (result) => result !== false && !result?.error;

export const ACTIVATION_BRANCHES = Object.freeze(['weight', 'rig', 'animation']);

/**
 * Activate Weight/Rig sections in two stages. The shared stage decodes the
 * model's weights, which every feature reads, and lets the Weight-ready state
 * paint. Then only the requested branches run, in parallel:
 * - weight: restore the saved bone selection, then sync Physics to it (Physics
 *   consumes the selected source rigs directly, so it never waits on the Rig);
 * - rig: build the model rig;
 * - animation: publish the game-clip library, which needs only the weights.
 * `activate(names)` may be called repeatedly with different branches (one call
 * per expanded section); later calls add work without cancelling earlier ones.
 * A branch that succeeds is kept until `invalidate()` (called on every model
 * rebaseline); a failed one retries on the next request without rerunning the
 * others, and a branch already running is shared by concurrent requests.
 */
export function createWeightRigActivationSession({
  getGeneration,
  ensureWeightsLoaded,
  branches = {},
  waitForWeightReadyPaint = afterWeightReadyPaint,
} = {}) {
  let activationSerial = 0;
  // Requests of the current generation, keyed by their branch list.
  let current = null;
  let painted = false;
  const done = new Map();
  const running = new Map();

  function runBranch(name, isCurrent) {
    if (done.has(name)) return Promise.resolve(done.get(name));
    if (running.has(name)) return running.get(name);
    const request = Promise.resolve()
      .then(() => branches[name]?.({ isCurrent }))
      .catch(failure)
      .then((result) => {
        if (isCurrent() && succeeded(result)) done.set(name, result);
        return result;
      })
      .finally(() => {
        if (running.get(name) === request) running.delete(name);
      });
    running.set(name, request);
    return request;
  }

  function activate(requested = ACTIVATION_BRANCHES) {
    const names = ACTIVATION_BRANCHES.filter((name) => requested.includes(name));
    const generation = getGeneration();
    if (current?.generation !== generation) current = { generation, serial: ++activationSerial, requests: new Map() };
    const session = current;
    const key = names.join(',');
    if (session.requests.has(key)) return session.requests.get(key);
    const isCurrent = () => session.serial === activationSerial && generation === getGeneration();

    const promise = (async () => {
      let weights;
      try {
        weights = await ensureWeightsLoaded();
      } catch (error) {
        return { weights: { loaded: false, ...failure(error) } };
      }
      if (!isCurrent() || !weights?.loaded || weights.error || weights.noWeights) return { weights };
      if (!painted) {
        await waitForWeightReadyPaint();
        if (!isCurrent()) return { weights, stale: true };
        painted = true;
      }
      const results = await Promise.all(names.map((name) => runBranch(name, isCurrent)));
      return {
        weights,
        ...Object.fromEntries(names.map((name, index) => [name, results[index]])),
        stale: !isCurrent(),
      };
    })().finally(() => {
      if (session.requests.get(key) === promise) session.requests.delete(key);
    });

    session.requests.set(key, promise);
    return promise;
  }

  function invalidate() {
    activationSerial += 1;
    current = null;
    painted = false;
    done.clear();
    running.clear();
  }

  return { activate, invalidate };
}
