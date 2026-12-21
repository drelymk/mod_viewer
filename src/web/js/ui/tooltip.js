// One themed tooltip bubble for every element that carries `data-tip`, in place of the
// platform's native `title` tooltip, which ignores the app's theme.

const SHOW_DELAY_MS = 250;
const GAP = 8;
const MARGIN = 8;

export function initTooltips() {
  const bubble = document.createElement('div');
  bubble.className = 'ui-tooltip';
  bubble.setAttribute('role', 'tooltip');
  bubble.hidden = true;
  document.body.append(bubble);
  let anchor = null;
  let timer = 0;
  const tipText = (target) => target?.dataset.tip || target?.selectedOptions?.[0]?.dataset.tip;

  const hide = () => {
    clearTimeout(timer);
    timer = 0;
    anchor = null;
    bubble.hidden = true;
  };
  const place = () => {
    const rect = anchor.getBoundingClientRect();
    const { width, height } = bubble.getBoundingClientRect();
    const left = rect.left + rect.width / 2 - width / 2;
    const below = rect.bottom + GAP;
    const top = below + height > innerHeight - MARGIN ? rect.top - GAP - height : below;
    bubble.style.left = `${Math.max(MARGIN, Math.min(left, innerWidth - width - MARGIN))}px`;
    bubble.style.top = `${Math.max(MARGIN, top)}px`;
  };
  const show = (target, delay) => {
    if (target === anchor || !tipText(target)) return;
    hide();
    anchor = target;
    timer = setTimeout(() => {
      const text = tipText(target);
      if (!target.isConnected || !text) return hide();
      bubble.textContent = text;
      bubble.hidden = false;
      place();
    }, delay);
  };
  // Native option menus cannot display the app bubble. Show the selected option's hint on the select.
  const tipOf = (event) => event.target.closest?.('[data-tip], select');

  document.addEventListener('mouseover', (event) => {
    const target = tipOf(event);
    if (target) show(target, SHOW_DELAY_MS);
  });
  document.addEventListener('mouseout', (event) => {
    if (anchor && !anchor.contains(event.relatedTarget)) hide();
  });
  document.addEventListener('focusin', (event) => {
    const target = tipOf(event);
    if (target?.matches(':focus-visible')) show(target, 0);
  });
  document.addEventListener('focusout', hide);
  document.addEventListener('pointerdown', hide, true);
  document.addEventListener('keydown', hide, true);
  document.addEventListener('scroll', hide, true);
  window.addEventListener('blur', hide);
}
