// Keep the displayed look whole while its neutral room is being prepared.
export function createCharacterLookTransition({ prepareNeutral, neutralReady, apply, onChange }) {
  const looks = ['classic', 'inspection', 'anime-studio', 'environment-matched'];
  let selection = 'classic';
  let status = 'ready';
  let revision = 0;
  let disposed = false;

  function request(look, retry = false) {
    if (disposed || !looks.includes(look)) return false;
    selection = look;
    const ticket = ++revision;
    const neutral = look === 'inspection' || look === 'anime-studio';
    if (!neutral || neutralReady()) {
      status = 'ready';
      apply(look);
      onChange?.();
      return true;
    }
    status = 'preparing';
    onChange?.();
    Promise.resolve()
      .then(() =>
        disposed || ticket !== revision ? false : prepareNeutral(retry, () => !disposed && ticket === revision),
      )
      .catch(() => false)
      .then((ready) => {
        if (disposed || ticket !== revision) return;
        status = ready ? 'ready' : 'failed';
        if (ready) apply(look);
        onChange?.();
      });
    return true;
  }

  return {
    request,
    getState: () => ({ selection, status }),
    dispose() {
      disposed = true;
      revision += 1;
    },
  };
}
