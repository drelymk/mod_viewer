// Viewport playback dock for the existing animation runtimes: a searchable
// clip/sequence picker, transport controls, and a scrubber that runs over a
// step bar while an authored sequence plays.

import {
  getAnimationPlaybackState,
  setAnimationFrame,
  setAnimationPaused,
  setAnimationPlaybackListener,
} from '../mesh/animation-runtime.js';
import { LANGUAGE_CHANGED, getLocale, t } from '../i18n/index.js';
import { getLoadedWeightRigFeature } from '../weight-rig/weight-rig-feature.js';
import { sortRigAnimations, splitRigClips } from '../weight-rig/rig-animation.js';
import { findDefaultAnimationId } from '../app/default-animation.js';
import { createAnimationPicker, setText } from './animation-picker.js';

const ICONS = {
  rest: '#icon-rest-pose',
  exclusive: '#icon-clip',
  clip: '#icon-clip',
  sequence: '#icon-sequence',
  face: '#icon-face',
};
const BY_NAME_MARK = '#icon-by-name';
const EXCLUSIVE_ANIMATION = ':exclusive';
const CLIP_FILTERS = [
  { id: 'all', label: 'animation.filterAll' },
  { id: 'clips', label: 'animation.filterClips' },
  { id: 'sequences', label: 'weightRig.animationSequences' },
  { id: 'shared', label: 'animation.filterShared' },
];
const EMPTY_CATALOG = Object.freeze({
  clips: [],
  sequences: [],
  byId: new Map(),
});

// Every whitespace-separated query term must occur in the name.
export function animationMatches(name, query) {
  const text = name.toLocaleLowerCase();
  return query
    .toLocaleLowerCase()
    .split(/\s+/)
    .every((term) => text.includes(term));
}

// Playback notifies every frame. Avoid redundant hidden-attribute mutations,
// which also wake the dock's visibility observer.
function setHidden(element, hidden) {
  if (element.hidden !== hidden) element.hidden = hidden;
}

function setProgress(slider) {
  const min = Number(slider.min);
  const span = Number(slider.max) - min;
  const ratio = span > 0 ? (Number(slider.value) - min) / span : 0;
  slider.style.setProperty('--progress', `${(Math.max(0, Math.min(1, ratio)) * 100).toFixed(2)}%`);
}

// Typing in an editable or activatable control keeps Space for that control.
function ownsSpace(target) {
  return (
    target instanceof Element &&
    (target.isContentEditable ||
      !!target.closest(
        'input, textarea, select, button, a[href], summary, .ace_editor, [role="textbox"], [role="option"], [role="button"], [role="tab"], [role="checkbox"], [role="switch"], [contenteditable]',
      ))
  );
}

export function initAnimationPlayback() {
  const $ = (id) => document.getElementById(id);
  const bar = $('animation-playback');
  const head = $('animation-clip-controls');
  const trigger = $('animation-clip');
  const previous = $('animation-previous');
  const next = $('animation-next');
  const face = $('animation-face');
  const faceTrigger = $('animation-expression');
  const settings = $('animation-settings');
  const settingsToggle = $('animation-settings-toggle');
  const secondaryRow = $('animation-secondary');
  const secondaryEnabled = $('animation-secondary-enabled');
  const secondaryStrength = $('animation-secondary-strength');
  secondaryEnabled.addEventListener('change', () =>
    getRig()?.setSecondaryMotion({ enabled: secondaryEnabled.checked }),
  );
  secondaryStrength.addEventListener('input', () =>
    getRig()?.setSecondaryMotion({ strength: secondaryStrength.value }),
  );
  const intensity = $('animation-intensity');
  intensity.addEventListener('input', () => getRig()?.setFacialWeight(intensity.value));

  const facePicker = createAnimationPicker({
    id: 'animation-face',
    trigger: faceTrigger,
    anchor: settings,
    labels: {
      search: 'animation.searchFaces',
      list: 'animation.face',
      empty: 'animation.noFaceMatches',
    },
    source(query) {
      const rig = getRig()?.getRigAnimationState();
      const faceRow = (id, name) => ({
        id,
        kind: 'face',
        icon: ICONS.face,
        name,
      });
      const rows = query ? [] : [faceRow('', t('animation.noExpression'))];
      const groups = new Map();
      for (const item of sortRigAnimations(rig?.facialLayers || [])) {
        if (!animationMatches(item.name, query)) continue;
        if (!groups.has(item.group)) groups.set(item.group, []);
        groups.get(item.group).push(faceRow(item.id, item.name));
      }
      for (const [group, items] of groups) {
        if (groups.size > 1) rows.push({ group: true, label: group, count: items.length });
        rows.push(...items);
      }
      return { rows, selected: rig?.facialId || '' };
    },
    onChoose: (row) => void getRig()?.selectFacialLayer(row.id),
  });

  function closeSettings({ focus = false } = {}) {
    if (settings.hidden) return;
    facePicker.close();
    settings.hidden = true;
    settingsToggle.setAttribute('aria-expanded', 'false');
    if (focus) settingsToggle.focus();
  }

  settingsToggle.addEventListener('click', () => {
    if (!settings.hidden) return closeSettings();
    picker.close();
    settings.hidden = false;
    settingsToggle.setAttribute('aria-expanded', 'true');
  });
  const outsideSettings = (target) =>
    !settings.contains(target) && !settingsToggle.contains(target) && !target.closest('#animation-face-picker');
  document.addEventListener('pointerdown', (event) => {
    if (!settings.hidden && outsideSettings(event.target)) closeSettings();
  });
  document.addEventListener('focusin', (event) => {
    if (!settings.hidden && outsideSettings(event.target)) closeSettings();
  });
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && !event.defaultPrevented && !settings.hidden && !facePicker.isOpen) {
      event.preventDefault();
      closeSettings({ focus: true });
    }
  });

  function syncFace(rig) {
    const layers = rig?.facialLayers;
    setHidden(face, !layers?.length || !rig.selected);
    if (face.hidden) {
      facePicker.close();
      return;
    }
    faceTrigger.disabled = rig.loading || rig.facialLoading;
    if (faceTrigger.disabled) facePicker.close();
    const current = layers.find((item) => item.id === rig.facialId);
    facePicker.setTrigger({
      kind: 'face',
      icon: ICONS.face,
      name: current?.name || t('animation.noExpression'),
      label: t('animation.face'),
    });
    intensity.disabled = !rig.facialId || faceTrigger.disabled;
    intensity.value = String(rig.facialWeight);
    setProgress(intensity);
    const percent = Math.round(rig.facialWeight * 100);
    intensity.setAttribute('aria-valuetext', `${percent}%`);
    setText($('animation-expression-percent'), `${percent}%`);
  }
  const transport = $('animation-transport');
  const button = $('animation-play-pause');
  const playIcon = button.querySelector('use');
  const stopButton = $('animation-stop');
  const propsSwitch = $('animation-props');
  const stillSwitch = $('animation-still');
  const slider = $('animation-frame');
  const steps = $('animation-steps');
  const timeline = steps.parentElement;
  const counter = $('animation-frame-counter');
  const message = $('animation-message');
  const tools = $('animation-tools');
  const toggle = $('animation-toggle-btn');

  let catalog = EMPTY_CATALOG;
  let catalogKey = null;
  let lastChoice = null;
  let exclusive = false;
  let collapsed = false;
  let stepSequence = null;

  const getRig = () => getLoadedWeightRigFeature();
  const rigState = () => getRig()?.getRigAnimationState();
  const usesRigPlayback = (rig) => !exclusive && !!rig?.clips.length;

  const describe = (choice) => {
    if (choice.kind === 'sequence') {
      const count = choice.item.steps.length;
      return t(`animation.stepCount.${count === 1 ? 'one' : 'many'}`, {
        count,
      });
    }
    const duration = Number(choice.item.duration);
    return choice.kind === 'clip' && Number.isFinite(duration) ? `${duration.toFixed(2)} s` : '';
  };

  // Ticks rerun sync at 60 Hz; the catalog only changes with the rig or locale.
  function refreshCatalog(rig, hasModAnimation) {
    const locale = getLocale();
    if (
      catalogKey?.clips === rig.clips &&
      catalogKey.sequences === rig.sequences &&
      catalogKey.locale === locale &&
      catalogKey.hasModAnimation === hasModAnimation
    )
      return false;
    catalogKey = {
      clips: rig.clips,
      sequences: rig.sequences,
      locale,
      hasModAnimation,
    };
    const { own: clips, shared } = splitRigClips(rig.clips);
    const sequences = sortRigAnimations(rig.sequences);
    catalog = {
      clips,
      shared,
      sequences,
      exclusive: hasModAnimation
        ? {
            kind: 'exclusive',
            id: EXCLUSIVE_ANIMATION,
            item: { name: t('animation.exclusive') },
          }
        : null,
      byId: new Map([
        ...clips.map((item) => [item.id, { kind: 'clip', pool: 'clips', id: item.id, item }]),
        ...shared.map((item) => [item.id, { kind: 'clip', pool: 'shared', id: item.id, item }]),
        ...sequences.map((item) => [item.id, { kind: 'sequence', pool: 'sequences', id: item.id, item }]),
      ]),
    };
    if (!catalog[picker.filter]?.length) picker.filter = 'all';
    stepSequence = null;
    return true;
  }

  // The filter row appears only when the rig has more than one kind of animation.
  function clipRows(query, filter) {
    const modChoice = catalog.exclusive;
    const showExclusive = !!modChoice && animationMatches(modChoice.item.name, query);
    const matches = Object.fromEntries(
      ['clips', 'sequences', 'shared'].map((pool) => [
        pool,
        catalog[pool].filter((item) => animationMatches(item.name, query)),
      ]),
    );
    const counts = {
      all: matches.clips.length + matches.sequences.length + matches.shared.length + Number(showExclusive),
      clips: matches.clips.length,
      sequences: matches.sequences.length,
      shared: matches.shared.length,
    };
    const present = ['clips', 'sequences', 'shared'].filter((pool) => catalog[pool].length);
    const groups = [
      ['clips', 'animation.filterClips', 'clip'],
      ['sequences', 'weightRig.animationSequences', 'sequence'],
      ['shared', 'animation.filterShared', 'clip'],
    ].filter(([pool]) => (filter === 'all' || filter === pool) && catalog[pool].length);
    const labelled = filter === 'all' && present.length > 1;
    const row = (choice) => ({
      id: choice.id,
      kind: choice.kind,
      icon: ICONS[choice.kind],
      name: choice.kind === 'rest' ? t('weightRig.animationRest') : choice.item.name,
      meta: choice.kind === 'rest' ? '' : describe(choice),
      // Sequences paired by clip names rather than game data carry a link mark and a hint.
      ...(choice.item?.by_name ? { mark: BY_NAME_MARK, tip: t('animation.byNameHint') } : {}),
      value: choice,
    });
    const rows = [];
    if (filter === 'all' && !query) rows.push(row({ kind: 'rest', id: '' }));
    if (filter === 'all' && showExclusive) rows.push(row(modChoice));
    for (const [pool, label, kind] of groups) {
      if (!matches[pool].length) continue;
      if (labelled)
        rows.push({
          group: true,
          label: t(label),
          count: matches[pool].length,
        });
      rows.push(...matches[pool].map((item) => row({ kind, id: item.id, item })));
    }
    return {
      rows,
      selected: exclusive ? EXCLUSIVE_ANIMATION : rigState()?.selected || '',
      filters: {
        show: present.length > 1,
        items: CLIP_FILTERS.map(({ id }) => ({
          id,
          count: counts[id],
          hidden: id !== 'all' && !present.includes(id),
        })),
      },
    };
  }

  const picker = createAnimationPicker({
    id: 'animation',
    trigger,
    anchor: bar,
    filters: CLIP_FILTERS,
    labels: {
      search: 'animation.search',
      list: 'animation.select',
      empty: 'animation.noMatches',
      type: 'animation.type',
    },
    source: clipRows,
    onChoose({ value: choice }) {
      exclusive = choice.kind === 'exclusive';
      if (exclusive) getRig()?.stopRigAnimation();
      else void getRig()?.selectRigAnimation(choice.id);
    },
  });
  function renderSteps(sequence, rig, live) {
    if (stepSequence !== sequence) {
      stepSequence = sequence;
      steps.replaceChildren(
        ...sequence.steps.map((step, index) => {
          const node = document.createElement('span');
          node.className = 'animation-step';
          node.style.flexGrow = String(Math.max(0.05, step.leave - step.start));
          node.dataset.tip = `${index + 1}. ${catalog.byId.get(step.clip)?.item.name || step.clip}`;
          return node;
        }),
      );
    }
    [...steps.children].forEach((node, index) => {
      const step = sequence.steps[index];
      const span = step.leave - step.start;
      const fill =
        !live || index > rig.step
          ? 0
          : index < rig.step || span <= 0
            ? 1
            : Math.max(0, Math.min(1, (rig.time - step.start) / span));
      node.style.setProperty('--fill', fill.toFixed(4));
      node.classList.toggle('active', live && index === rig.step);
    });
  }

  function syncChoice(choice) {
    const kind = choice?.kind || 'rest';
    picker.setTrigger({
      kind,
      icon: ICONS[kind],
      name: choice?.item.name || t('weightRig.animationRest'),
      meta: choice ? describe(choice) : '',
      label: t('animation.select'),
    });
  }

  function syncRig(rig, choice) {
    stopButton.disabled = !rig.selected && !rig.loading;
    setHidden($('animation-props-row'), !rig.hasProps);
    setHidden($('animation-still-row'), !rig.hasCharacters);
    propsSwitch.checked = !!getRig()?.getRigPropsShown();
    stillSwitch.checked = !!getRig()?.getRigStillHidden();
    const sequence = choice?.kind === 'sequence' ? choice.item : null;
    // A playing sequence scrubs along its whole timeline over the step bar.
    const live = !!sequence && !rig.loading && rig.stepCount === sequence.steps.length;
    timeline.classList.toggle('sequence', !!sequence);
    setHidden(slider, false);
    setHidden(steps, !sequence);
    if (sequence) renderSteps(sequence, rig, live);
    else stepSequence = null;
    // The scrubber covers the step bar, so it names the playing step.
    slider.dataset.tip = live ? steps.children[rig.step]?.dataset.tip || '' : '';
    const position = live ? rig.sequenceTime : rig.time;
    const duration = live ? rig.sequenceDuration : rig.duration;
    slider.disabled = rig.loading || !duration;
    slider.min = '0';
    slider.max = String(duration || 1);
    slider.step = '0.001';
    slider.value = String(position);
    setProgress(slider);
    slider.setAttribute('aria-label', t('weightRig.animationTime'));
    const time = `${position.toFixed(2)} / ${duration.toFixed(2)} s`;
    slider.setAttribute('aria-valuetext', time);
    const error = rig.errorKey ? t(rig.errorKey) : rig.error;
    setHidden(message, !error);
    setText(message, error || '');
    setHidden(counter, !!error);
    setText(
      counter,
      rig.loading || rig.facialLoading
        ? t('weightRig.animationLoading')
        : live
          ? `${t('weightRig.animationSequenceStep', { step: rig.step + 1, count: rig.stepCount })} · ${time}`
          : time,
    );
  }

  function sync(state = getAnimationPlaybackState()) {
    const rig = rigState();
    const hasRig = !!rig?.clips.length;
    if (!hasRig || !state.hasModAnimation || rig.selected) exclusive = false;
    const useRig = usesRigPlayback(rig);
    const canSeek = useRig || state.canSeek;
    const paused = useRig ? !rig.playing : state.paused;
    const available = useRig || state.available;
    const docked = hasRig || canSeek;
    setHidden(bar, !docked || collapsed);
    setHidden(
      settingsToggle,
      !useRig || !rig?.selected || !(rig.facialLayers?.length || rig.hasSecondary || rig.hasProps || rig.hasCharacters),
    );
    if (bar.hidden || settingsToggle.hidden) closeSettings();
    if (bar.hidden || !hasRig) picker.close();
    setHidden(tools, !available && !docked);
    setHidden(toggle, !docked);
    toggle.classList.toggle('active', !collapsed);
    toggle.setAttribute('aria-pressed', String(!collapsed));
    const toggleLabel = t(collapsed ? 'animation.showControls' : 'animation.hideControls');
    toggle.dataset.tip = toggleLabel;
    toggle.setAttribute('aria-label', toggleLabel);
    // A collapsed dock leaves its play button beside the toggle.
    setHidden(button, !available);
    button.disabled = useRig && rig.loading;
    if (canSeek && !collapsed) {
      if (button.parentElement !== transport) transport.insertBefore(button, settingsToggle.nextSibling);
    } else if (button.parentElement !== tools) tools.append(button);
    const label = t(paused ? 'animation.play' : 'animation.pause');
    const tip = `${label} (Space)`;
    if (button.dataset.tip !== tip) button.dataset.tip = tip;
    if (button.getAttribute('aria-label') !== label) button.setAttribute('aria-label', label);
    const icon = paused ? '#icon-play' : '#icon-pause';
    if (playIcon.getAttribute('href') !== icon) playIcon.setAttribute('href', icon);
    bar.classList.toggle('playing', !paused);
    setHidden(head, !hasRig);
    setHidden(transport, !canSeek);
    syncFace(useRig ? rig : null);
    setHidden(secondaryRow, !useRig || !rig.hasSecondary || !rig.selected);
    if (!secondaryRow.hidden) {
      secondaryEnabled.checked = rig.secondaryEnabled;
      secondaryStrength.disabled = !rig.secondaryEnabled;
      secondaryStrength.value = String(rig.secondaryStrength);
      setProgress(secondaryStrength);
      secondaryStrength.setAttribute('aria-valuetext', `${Math.round(rig.secondaryStrength * 100)}%`);
      setText($('animation-secondary-percent'), `${Math.round(rig.secondaryStrength * 100)}%`);
    }
    if (hasRig) {
      if (refreshCatalog(rig, state.hasModAnimation) && picker.isOpen) picker.render('selected');
      if (rig.selected) lastChoice = rig.selected;
      const choice = exclusive ? catalog.exclusive : catalog.byId.get(rig.selected);
      syncChoice(choice);
      if (useRig) return syncRig(rig, choice);
    } else if (catalogKey) {
      catalogKey = null;
      catalog = EMPTY_CATALOG;
      lastChoice = null;
    }
    stepSequence = null;
    setHidden(steps, true);
    timeline.classList.remove('sequence');
    slider.dataset.tip = '';
    setHidden(message, true);
    stopButton.disabled = false;
    slider.disabled = false;
    slider.step = '1';
    slider.setAttribute('aria-label', t('animation.frame'));
    setHidden(slider, !canSeek);
    setHidden(counter, !canSeek);
    if (state.frame === null) return;
    slider.min = String(state.frameStart);
    slider.max = String(state.frameEnd);
    slider.value = String(state.frame);
    setProgress(slider);
    const text = t('animation.frameCounter', {
      frame: state.frame,
      end: state.frameEnd,
    });
    slider.setAttribute('aria-valuetext', text);
    setText(counter, text);
  }

  function togglePlayback() {
    const state = rigState();
    if (!usesRigPlayback(state)) return setAnimationPaused(!getAnimationPlaybackState().paused);
    if (state.selected && state.duration) return getRig().setRigAnimationPlaying(!state.playing);
    // Play after Stop resumes the last choice instead of jumping to the first clip.
    const id =
      state.selected ||
      (catalog.byId.has(lastChoice)
        ? lastChoice
        : findDefaultAnimationId(state) || catalog.clips[0]?.id || catalog.shared[0]?.id || state.clips[0].id);
    void getRig().selectRigAnimation(id);
  }

  // Previous/Next stay within the current kind, in the picker's order.
  function advance(direction) {
    const state = rigState();
    if (!state?.clips.length) return;
    const current = catalog.byId.get(state.selected || lastChoice);
    const pool = catalog[current?.pool || (catalog.clips.length ? 'clips' : 'shared')];
    const index = pool.findIndex((item) => item.id === current?.id);
    const target = index < 0 ? (direction > 0 ? 0 : pool.length - 1) : (index + direction + pool.length) % pool.length;
    void getRig().selectRigAnimation(pool[target].id);
  }

  button.addEventListener('click', togglePlayback);
  stopButton.addEventListener('click', () => {
    if (usesRigPlayback(rigState())) return getRig().stopRigAnimation();
    const state = getAnimationPlaybackState();
    setAnimationPaused(true);
    if (state.frameStart !== null) setAnimationFrame(state.frameStart);
  });
  slider.addEventListener('input', () => {
    setProgress(slider);
    if (usesRigPlayback(rigState())) getRig().seekRigAnimation(slider.value);
    else setAnimationFrame(slider.value);
  });
  // Shows or hides every game prop (on by default); the Weight/Rig panel checkbox mirrors this.
  propsSwitch.addEventListener('change', () => getRig()?.setRigPropsShown(propsSwitch.checked));
  stillSwitch.addEventListener('change', () => getRig()?.setRigStillHidden(stillSwitch.checked));
  previous.addEventListener('click', () => advance(-1));
  next.addEventListener('click', () => advance(1));
  toggle.addEventListener('click', () => {
    collapsed = !collapsed;
    sync();
  });

  document.addEventListener('keydown', (event) => {
    if (
      event.key !== ' ' ||
      event.repeat ||
      event.defaultPrevented ||
      event.ctrlKey ||
      event.metaKey ||
      event.altKey ||
      event.isComposing ||
      button.hidden ||
      button.disabled ||
      ownsSpace(event.target) ||
      document.querySelector('.modal-backdrop.show, .dialog-backdrop.show')
    )
      return;
    event.preventDefault();
    togglePlayback();
  });

  for (const name of [
    'mod-viewer-model-animation-changed',
    'mod-viewer-model-weight-changed',
    'mod-viewer-model-rig-changed',
    'mod-viewer-weight-rig-activation-changed',
    LANGUAGE_CHANGED,
  ])
    window.addEventListener(name, () => sync());
  setAnimationPlaybackListener(sync);
}
